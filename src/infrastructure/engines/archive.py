"""压缩归档引擎适配器：ZIP / 7Z / TAR / TAR.GZ / TAR.XZ 压缩与解压，RAR 只读解压。

要点（见架构文档第十一章、第十五、十六章）：
- 写入：ZIP 自动置 UTF-8 标记（bit 11），TAR 用 PAX 格式保存 UTF-8 长名；
  7Z 用 py7zr（LZMA2，条目名原生 UTF-16，中文名跨平台天然互通）；
- 读取：无标记 ZIP 用编码探测还原中文名；7Z / RAR 先校验安全路径再抽取；
  防 Zip Slip / 路径穿越；剥离 Mac 元数据；
- 密码：ZIP（ZipCrypto 用标准库，AES 用 pyzipper）、7Z（py7zr）、RAR（rarfile）
  均通过 preset["password"] 传入；创建时 ZIP 写 AES-256、7Z 同时加密头部，
  TAR/GZ 等不支持加密的目标会明确拒绝；解压缺密码或密码错误给出可读中文原因；
- RAR 为专有格式，只提供解压（rarfile + UnRAR/unar 外部后端），不提供压缩输出；
- 产物：压缩输出是文件，解压输出是目录（由存储层规划好传入）。
"""
from __future__ import annotations

import bz2
import gzip
import lzma
import os
import re
import shutil
import stat
import sys
import tarfile
import tempfile
import time
import zipfile
from pathlib import Path

from domain.model import Job, Result
from infrastructure.archive_codec import (
    decode_zip_name,
    is_macos_junk,
    safe_parts,
)

TAR_MODES = {"tar": "w", "tar.gz": "w:gz", "tar.xz": "w:xz",
             "tar.bz2": "w:bz2"}
SEVENZ_MAGIC = b"7z\xbc\xaf\x27\x1c"
RAR_MAGIC = b"Rar!"
ZSTD_MAGIC = b"\x28\xb5\x2f\xfd"
LZ4_MAGIC = b"\x04\x22\x4d\x18"   # LZ4 frame 标准魔数（小端 0x184D2204）
ZIP_AES_METHOD = 99   # ZIP 规范里 AES 加密条目的压缩方式标记

# 解压体积与条目上限：防止压缩炸弹把磁盘写满（可用环境变量调整）
MAX_EXTRACT_MB = int(os.environ.get("OMNIFORM_MAX_EXTRACT_MB", "8192"))
MAX_EXTRACT_BYTES = MAX_EXTRACT_MB * 1024 * 1024
MAX_EXTRACT_ENTRIES = int(os.environ.get("OMNIFORM_MAX_EXTRACT_ENTRIES", "200000"))

# 分卷命名：归档名 + .001 / .002；7-Zip / WinRAR / HJSplit 都按这个约定认卷。
# 卷号位数 1–6 位都认（7-Zip 默认 .001，HJSplit 与部分老工具用 .1），
# 读卷时按数值排序，混用位宽也能顺序拼回。
_VOLUME_RE = re.compile(r"^(?P<base>.+\.(?P<kind>zip|7z))\.(?P<num>\d{1,6})$", re.I)
DEFAULT_VOLUME_MB = 100
MAX_VOLUME_MB = 4096

_RAR_TOOL_READY = False


# 归档失败的文案口径本来就统一（密码错误 / 已加密 / 损坏 / 解压失败…），
# 40 多处 raise 逐一手写 code 既重复又容易漏，于是在异常构造处按关键词归纳；
# 需要精确控制的调用方显式传 code 覆盖（缺库、缺解压工具就是这么写的）。
_CODE_RULES: tuple[tuple[str, str], ...] = (
    ("没有内置 Zstandard", "archive.zstd_unsupported"),
    ("密码错误", "archive.bad_password"),
    ("已加密，请输入密码", "archive.password_required"),
    ("不支持的加密或压缩方式", "archive.unsupported_encryption"),
    ("非首卷", "archive.volume_not_first"),
    ("压缩包损坏", "archive.corrupt"),
    ("数据不完整", "archive.corrupt"),
    ("支持库", "archive.lib_missing"),
    ("请先运行 安装依赖", "archive.lib_missing"),
    ("只能压缩单个文件", "archive.single_file_only"),
    ("解压体积超过上限", "archive.too_large"),
    ("解压后体积约", "archive.too_large"),
    ("条目超过上限", "archive.too_many_entries"),
    ("条目过多", "archive.too_many_entries"),
    ("解压失败", "archive.extract_failed"),
    ("压缩失败", "archive.compress_failed"),
)

_LIMIT_MB_RE = re.compile(r"上限 (\d+) MB")
_LIMIT_COUNT_RE = re.compile(r"上限 (\d+)")


def _classify_problem(message: str) -> tuple[str | None, dict]:
    """按文案归出 (错误码, 参数)；认不出就返回 (None, {}) 走原文。"""
    for needle, code in _CODE_RULES:
        if needle not in message:
            continue
        params: dict = {}
        if code == "archive.too_large":
            found = _LIMIT_MB_RE.search(message)
            if found:
                params["limit"] = found.group(1)
        elif code == "archive.too_many_entries":
            found = _LIMIT_COUNT_RE.search(message)
            if found:
                params["limit"] = found.group(1)
        elif code == "archive.single_file_only":
            params["ext"] = message.split(" ", 1)[0]
        elif code in ("archive.extract_failed", "archive.compress_failed"):
            _, _, detail = message.partition("：")
            if detail:
                params["detail"] = detail
        return code, params
    return None, {}


class _ArchiveProblem(Exception):
    """可直接展示给用户的归档错误（不再套一层"压缩操作失败"前缀）。

    `code` 是可选的错误码，接口层按语言重新渲染；不传则按文案自动归纳，
    都认不出时接口层仍显示中文原文。
    """

    def __init__(self, message: str, code: str | None = None,
                 params: dict | None = None) -> None:
        super().__init__(message)
        inferred_code, inferred_params = _classify_problem(message)
        self.code = code or inferred_code
        self.params = dict(inferred_params if params is None else params)


def _volume_info(path: Path) -> tuple[str, int, str] | None:
    """识别 .zip.001 / .7z.001 分卷，返回 (归档基名, 卷号, 类型)。"""
    m = _VOLUME_RE.match(path.name)
    if not m:
        return None
    return m.group("base"), int(m.group("num")), m.group("kind").lower()


def _volume_size_bytes(preset: dict) -> int:
    """每卷大小（MB）：默认 100 MB，限制在 1 MB ~ 4 GB，避免误填把磁盘写爆。"""
    raw = preset.get("volume_size")
    if raw is None or raw == "":
        raw = DEFAULT_VOLUME_MB
    try:
        mb = int(raw)
    except (TypeError, ValueError):
        mb = DEFAULT_VOLUME_MB
    return max(1, min(MAX_VOLUME_MB, mb)) * 1024 * 1024


def _py7zr():
    """按需导入 py7zr：未装依赖时只影响 7Z 路径，不拖垮其他格式。"""
    try:
        import py7zr
    except ImportError as exc:  # pragma: no cover - 依赖缺失时给出可操作提示
        raise _ArchiveProblem(
            "缺少 7Z 支持库 py7zr，请先运行 安装依赖.bat / install.sh 安装依赖。"
        ) from exc
    return py7zr


def _pyzipper():
    """按需导入 pyzipper：仅加密 ZIP 需要，未安装不影响普通 ZIP。"""
    try:
        import pyzipper
    except ImportError as exc:  # pragma: no cover
        raise _ArchiveProblem(
            "创建加密 ZIP 需要 pyzipper，请先运行 安装依赖.bat / install.sh。"
        ) from exc
    return pyzipper


def _zstd():
    """按需导入 Zstandard：Python 3.14+ 标准库，旧版本给出可读提示。"""
    try:
        from compression import zstd
    except ImportError as exc:  # pragma: no cover - 3.13 及以下
        raise _ArchiveProblem(
            "当前 Python 版本没有内置 Zstandard；请升级到 Python 3.14+，"
            "或先使用 tar.gz / 7z。"
        ) from exc
    return zstd


def _brotli():
    """按需导入 brotli：py7zr 已作为传递依赖安装，缺失时只影响 .br。"""
    try:
        import brotli
    except ImportError as exc:  # pragma: no cover
        raise _ArchiveProblem(
            "缺少 Brotli 支持库 brotli，请先运行 安装依赖.bat / install.sh。"
        ) from exc
    return brotli


def _lz4():
    """按需导入 lz4.frame：只影响 .lz4，缺失时给出可操作提示。"""
    try:
        import lz4.frame
    except ImportError as exc:  # pragma: no cover
        raise _ArchiveProblem(
            "缺少 LZ4 支持库 lz4，请先运行 安装依赖.bat / install.sh 安装依赖。"
        ) from exc
    return lz4.frame


def _zstd_is_tar(path: Path) -> bool:
    """解压前 512 字节，看里面是不是 tar（扩展名被改成 .zst 也能认）。"""
    zstd = _zstd()
    try:
        with zstd.open(path, "rb") as f:
            head = f.read(512)
    except Exception:
        return False
    return len(head) > 262 and head[257:262] == b"ustar"


def _find_unrar() -> Path | None:
    """定位 UnRAR 可执行文件：环境变量 > 可写根/包内 tools > PATH。"""
    candidates: list[Path] = []
    env_path = os.environ.get("UNRAR_PATH")
    if env_path:
        candidates.append(Path(env_path))
    from paths import tool_roots

    names = ("UnRAR.exe", "unrar.exe", "unrar") if os.name == "nt" else ("unrar", "UnRAR")
    for root in tool_roots():
        tools_dir = root / "tools" / "unrar"
        candidates.extend(tools_dir / name for name in names)
    for name in ("unrar", "UnRAR", "UnRAR.exe"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))
    return next((c for c in candidates if c.is_file()), None)


def _rarfile_mod():
    """按需导入 rarfile 并绑定解压后端；缺库/缺工具时抛可读的 _ArchiveProblem。"""
    global _RAR_TOOL_READY
    try:
        import rarfile
    except ImportError as exc:
        raise _ArchiveProblem(
            "缺少 RAR 支持库 rarfile，请先运行 安装依赖.bat / install.sh 安装依赖。",
            code="engine.rarfile_missing",
        ) from exc
    if not _RAR_TOOL_READY:
        exe = _find_unrar()
        if exe:
            rarfile.UNRAR_TOOL = str(exe)
        try:
            rarfile.tool_setup(force=True)
        except Exception as exc:
            raise _ArchiveProblem(
                "未找到 RAR 解压工具：请确认 tools/unrar/ 下存在 UnRAR，"
                "或安装 unrar / unar 并加入 PATH。",
                code="engine.unrar_missing",
            ) from exc
        _RAR_TOOL_READY = True
    return rarfile


def _unique_namer():
    """生成归档条目重名消解器：同名自动加 -1、-2（保留扩展名）。"""
    seen: set[str] = set()

    def unique(name: str) -> str:
        name = name.replace("\\", "/").lstrip("/")
        if name in seen:
            stem, dot, suffix = name.rpartition(".")
            if dot:
                i = 1
                while f"{stem}-{i}.{suffix}" in seen:
                    i += 1
                name = f"{stem}-{i}.{suffix}"
            else:
                i = 1
                while f"{name}-{i}" in seen:
                    i += 1
                name = f"{name}-{i}"
        seen.add(name)
        return name

    return unique


class _CountingReader:
    """给解压流套一层计数器：按已读压缩字节数回报真实进度。"""

    def __init__(self, fh, total: int, on_tick) -> None:
        self._fh = fh
        self._total = max(total, 1)
        self._done = 0
        self._on_tick = on_tick

    def read(self, size: int = -1) -> bytes:
        data = self._fh.read(size)
        self._done += len(data)
        self._on_tick(min(0.95, 0.05 + 0.9 * self._done / self._total))
        return data

    def __getattr__(self, name):
        return getattr(self._fh, name)


class _GuardWriter:
    """解压写出计数器：流式格式没有声明体积，只能边写边挡住压缩炸弹。"""

    def __init__(self, fh) -> None:
        self._fh = fh
        self.written = 0

    def write(self, data: bytes) -> int:
        self.written += len(data)
        if self.written > MAX_EXTRACT_BYTES:
            raise _ArchiveProblem(
                f"解压体积超过上限 {MAX_EXTRACT_MB} MB，已中止（疑似压缩炸弹）。"
            )
        return self._fh.write(data)


class ArchiveEngine:
    """标准库实现的归档引擎，三平台无外部依赖。"""

    def available(self) -> bool:
        return True

    @staticmethod
    def _tick(job: Job, done: int, total: int) -> None:
        """按条目数推进进度（0~1，界面层再换算成百分比）。"""
        if total > 0:
            job.progress = round(0.05 + 0.9 * done / total, 3)

    @staticmethod
    def _guard_size(entries: int, total_bytes: int) -> None:
        """解压前先看声明体积/条目数：明显是压缩炸弹就直接拒绝，不落盘。"""
        if entries > MAX_EXTRACT_ENTRIES:
            raise _ArchiveProblem(
                f"压缩包条目过多（{entries} 个，上限 {MAX_EXTRACT_ENTRIES}），已中止。"
            )
        if total_bytes > MAX_EXTRACT_BYTES:
            raise _ArchiveProblem(
                f"解压后体积约 {total_bytes / 1024 / 1024:.0f} MB，"
                f"超过上限 {MAX_EXTRACT_MB} MB，已中止（疑似压缩炸弹）。"
            )

    def run(self, job: Job, preset: dict, output: Path) -> Result:
        try:
            if job.target_format.ext == "unzip":
                return self._extract(job, preset, output)
            if job.target_format.ext in ("zip-split", "7z-split"):
                return self._split_archive(job, preset, output)
            return self._compress(job, preset, output)
        except _ArchiveProblem as exc:
            return Result.failure(str(exc), code=exc.code, params=exc.params)
        except Exception as exc:
            return Result.failure(f"压缩操作失败：{exc}")

    # ---------------------------------------------------------------- 压缩
    def _compress(self, job: Job, preset: dict, output: Path) -> Result:
        output.parent.mkdir(parents=True, exist_ok=True)
        ext = job.target_format.ext
        password = str(preset.get("password") or "")
        if password and ext not in ("zip", "7z"):
            return Result.failure(
                f"{ext.upper()} 不支持加密；需要密码保护请选择 ZIP（AES-256）或 7Z。"
            )
        if ext == "zip":
            n = self._write_zip(job, preset, output, password)
        elif ext == "7z":
            n = self._write_7z(job, preset, output, password)
        elif ext in TAR_MODES:
            n = self._write_tar(job, preset, output, ext)
        elif ext == "tar.zst":
            n = self._write_tar_zst(job, preset, output)
        elif ext in ("gz", "xz", "bz2", "zst", "br", "lz4"):
            n = self._write_stream(job, preset, output, ext)
        else:
            return Result.failure(f"不支持输出为 {ext} 的压缩格式")
        if n == 0:
            return Result.failure("没有可压缩的文件。")
        return Result.success(output)

    def _split_archive(self, job: Job, preset: dict, output: Path) -> Result:
        """分卷压缩：先在建临时归档，再按固定大小切成 .zip.001 / .7z.001。

        7-Zip、WinRAR 的分卷就是“完整归档的顺序字节切片”，所以这里不依赖
        外部 7z 命令，也不引入额外库；产物可直接用 7-Zip 打开第一卷。
        """
        output.mkdir(parents=True, exist_ok=True)
        kind = "zip" if job.target_format.ext == "zip-split" else "7z"
        stem = Path(job.primary_source.name).stem or "归档"
        # 中文/空格名保持原样；去掉 Windows 文件名非法字符，避免建不出文件
        stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", stem).strip(" .") or "归档"
        volume = _volume_size_bytes(preset)
        password = str(preset.get("password") or "")

        with tempfile.TemporaryDirectory(prefix=".omniform-vol-", dir=output.parent) as td:
            temp = Path(td) / f"{stem}.{kind}"
            if kind == "zip":
                n = self._write_zip(job, preset, temp, password)
            else:
                n = self._write_7z(job, preset, temp, password)
            if n == 0:
                return Result.failure("没有可压缩的文件。")
            size = temp.stat().st_size
            if size <= volume:
                # 整包还不够一卷：切出来就是一个孤零零的 .001，用户拿到手双击打不开，
                # 也不符合“分卷”的本意。这种情况直接给完整归档，并在结果里说明。
                whole = output / f"{stem}.{kind}"
                shutil.move(str(temp), str(whole))
                job.progress = 0.99
                return Result.success(output)
            width = max(3, len(str(max(1, (size + volume - 1) // volume))))
            job.progress = 0.7
            index = 1
            done = 0
            with open(temp, "rb") as rf:
                while True:
                    part = output / f"{stem}.{kind}.{index:0{width}d}"
                    written = 0
                    with open(part, "wb") as wf:
                        while written < volume:
                            chunk = rf.read(min(1 << 20, volume - written))
                            if not chunk:
                                break
                            wf.write(chunk)
                            written += len(chunk)
                            done += len(chunk)
                    if written == 0:
                        part.unlink(missing_ok=True)
                        break
                    index += 1
                    if size:
                        job.progress = round(0.7 + 0.28 * min(1.0, done / size), 3)
                    if done >= size:
                        break
            # 落盘自检：卷数、每卷字节、连续性任何一项不对就删掉半成品报错，
            # 不把“看起来生成成功”的坏分卷交给用户。
            expected = (size + volume - 1) // volume
            produced = sorted(output.glob(f"{stem}.{kind}.*"))
            if len(produced) != expected:
                for part in produced:
                    part.unlink(missing_ok=True)
                return Result.failure(
                    f"分卷产物校验失败：应有 {expected} 卷，实际 {len(produced)} 卷，已清理。"
                )
            for i, part in enumerate(produced, 1):
                want = volume if i < expected else size - volume * (expected - 1)
                got = part.stat().st_size
                if got != want:
                    for leftover in produced:
                        leftover.unlink(missing_ok=True)
                    return Result.failure(
                        f"分卷产物校验失败：第 {i} 卷应为 {want} 字节，实际 {got} 字节，已清理。"
                    )
        job.progress = 0.99
        return Result.success(output)

    def _write_zip(self, job: Job, preset: dict, output: Path,
                   password: str = "") -> int:
        rel_map = preset.get("relative_paths") or {}
        level = int(preset.get("compress_level", 6))
        unique = _unique_namer()

        # 先收集条目再写：只有先知道总数，进度才是真实的
        items: list[tuple[Path, str]] = []
        for src in job.sources:
            src = Path(src)
            if src.is_dir():
                for p in sorted(src.rglob("*")):
                    rel = p.relative_to(src).as_posix()
                    arc = unique(f"{src.name}/{rel}")
                    if p.is_dir() and not p.is_symlink():
                        items.append((p, arc + "/"))
                    else:
                        items.append((p, arc))
            elif src.exists():
                items.append((src, unique(rel_map.get(str(src)) or src.name)))

        total = len(items)
        if password:
            pyzipper = _pyzipper()
            zf_ctx = pyzipper.AESZipFile(
                output, "w", compression=pyzipper.ZIP_DEFLATED,
                compresslevel=level, encryption=pyzipper.WZ_AES,
            )
            zf_ctx.setpassword(password.encode("utf-8"))
        else:
            zf_ctx = zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED,
                                     compresslevel=level)
        with zf_ctx as zf:
            for i, (path, arc) in enumerate(items, 1):
                self._zip_add(zf, path, arc)
                self._tick(job, i, total)
        return total

    def _zip_add(self, zf: zipfile.ZipFile, path: Path, arcname: str) -> None:
        st = path.lstat()
        try:
            mtime = time.localtime(st.st_mtime)[:6]
        except (ValueError, OverflowError):
            mtime = time.localtime()[:6]
        zi = getattr(zf, "zipinfo_cls", zipfile.ZipInfo)(arcname, date_time=mtime)
        zi.create_system = 3  # Unix：让权限位在 Mac/Linux 解压时生效
        if stat.S_ISLNK(st.st_mode):
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = (stat.S_IFLNK | 0o777) << 16
            zf.writestr(zi, os.readlink(path).encode("utf-8", "replace"))
        elif path.is_dir():
            zi.compress_type = zipfile.ZIP_STORED
            zi.external_attr = ((stat.S_IFDIR | 0o755) << 16) | 0x10
            zf.writestr(zi, b"")
        else:
            zi.compress_type = zipfile.ZIP_DEFLATED
            zi.external_attr = (stat.S_IFREG | (st.st_mode & 0o777)) << 16
            # 流式写入：大文件不再整块读进内存
            with open(path, "rb") as rf, zf.open(zi, "w") as wf:
                shutil.copyfileobj(rf, wf, 1 << 20)

    def _write_stream(self, job: Job, preset: dict, output: Path,
                      ext: str) -> int:
        """单文件流压缩：gz / xz / bz2 / zst / br / lz4。

        这不是“归档”，不能装多个文件或目录；多文件请用 tar.gz / tar.bz2 /
        tar.zst / zip / 7z。保留原文件名做前缀，输出如 报告.txt.zst。
        """
        if len(job.sources) != 1:
            raise _ArchiveProblem(
                f"{ext} 只能压缩单个文件；多个文件请选择 tar.gz、tar.bz2、"
                "tar.zst、zip 或 7z。"
            )
        src = Path(job.sources[0])
        if not src.is_file():
            raise _ArchiveProblem(
                f"{ext} 只能压缩单个文件；文件夹请选择 tar.gz、tar.bz2、"
                "tar.zst、zip 或 7z。"
            )

        level = max(0, min(9, int(preset.get("compress_level", 6))))
        total = max(1, src.stat().st_size)
        done = 0
        try:
            if ext == "br":
                brotli = _brotli()
                comp = brotli.Compressor(quality=max(0, min(11, level + 2)))
                with open(output, "wb") as writer, open(src, "rb") as reader:
                    while True:
                        chunk = reader.read(1 << 20)
                        if not chunk:
                            break
                        writer.write(comp.process(chunk))
                        done += len(chunk)
                        self._tick(job, done, total)
                    writer.write(comp.finish())
                return 1

            if ext == "lz4":
                lz4 = _lz4()
                writer = lz4.open(
                    output, "wb", compression_level=max(1, min(16, level + 3))
                )
            elif ext == "gz":
                writer = gzip.open(output, "wb", compresslevel=level)
            elif ext == "xz":
                writer = lzma.open(output, "wb", preset=level)
            elif ext == "zst":
                zstd = _zstd()
                if src.stat().st_size == 0:
                    # zstd.open 对空输入不会写出帧，单独写一个合法空帧
                    output.write_bytes(zstd.compress(b""))
                    self._tick(job, 1, 1)
                    return 1
                writer = zstd.open(
                    output, "wb", level=max(1, min(19, level + 3))
                )
            else:
                writer = bz2.open(output, "wb", compresslevel=max(1, level))
            with writer, open(src, "rb") as reader:
                while True:
                    chunk = reader.read(1 << 20)
                    if not chunk:
                        break
                    writer.write(chunk)
                    done += len(chunk)
                    self._tick(job, done, total)
        except Exception:
            output.unlink(missing_ok=True)
            raise
        return 1

    def _tar_items(self, job: Job, preset: dict) -> tuple[list[tuple[Path, str]], int]:
        rel_map = preset.get("relative_paths") or {}
        unique = _unique_namer()
        items: list[tuple[Path, str]] = []
        count = 0
        for src in job.sources:
            src = Path(src)
            if src.is_dir():
                items.append((src, unique(src.name)))
                for p in sorted(src.rglob("*")):
                    rel = p.relative_to(src).as_posix()
                    items.append((p, unique(f"{src.name}/{rel}")))
                count += len(list(src.rglob("*"))) or 1
            elif src.exists():
                items.append((src, unique(rel_map.get(str(src)) or src.name)))
                count += 1
        return items, count

    def _write_tar(self, job: Job, preset: dict, output: Path, ext: str) -> int:
        items, count = self._tar_items(job, preset)
        total = len(items)
        with tarfile.open(output, TAR_MODES[ext], format=tarfile.PAX_FORMAT) as tf:
            for i, (path, arc) in enumerate(items, 1):
                # recursive=False：逐条加入，进度才能按条目推进
                tf.add(path, arcname=arc, recursive=False)
                self._tick(job, i, total)
        return count

    def _write_tar_zst(self, job: Job, preset: dict, output: Path) -> int:
        """tar.zst：tar 流直接写进 Zstandard 压缩流，不落中间 tar 文件。"""
        zstd = _zstd()
        items, count = self._tar_items(job, preset)
        total = len(items)
        level = max(0, min(9, int(preset.get("compress_level", 6))))
        with zstd.open(output, "wb", level=max(1, min(19, level + 3))) as zw:
            # w| 是流式 tar，不要求底层文件可 seek
            with tarfile.open(fileobj=zw, mode="w|",
                              format=tarfile.PAX_FORMAT) as tf:
                for i, (path, arc) in enumerate(items, 1):
                    tf.add(path, arcname=arc, recursive=False)
                    self._tick(job, i, total)
        return count

    def _write_7z(self, job: Job, preset: dict, output: Path,
                  password: str = "") -> int:
        """写 7Z：LZMA2 压缩，条目名 UTF-16（中文名三平台天然一致）。

        传密码时同时开启头部加密：没有密码连文件名都看不到。
        """
        py7zr = _py7zr()
        rel_map = preset.get("relative_paths") or {}
        # 复用界面/CLI 的质量滑杆作压缩等级 0-9（7z 默认 6 均衡）
        level = max(0, min(9, int(preset.get("compress_level", 6))))
        filters = [{"id": py7zr.FILTER_LZMA2, "preset": level}]
        unique = _unique_namer()

        items: list[tuple[Path, str, bool]] = []
        count = 0
        for src in job.sources:
            src = Path(src)
            if src.is_dir():
                before = len(items)
                for p in sorted(src.rglob("*")):
                    rel = p.relative_to(src).as_posix()
                    is_empty_dir = (p.is_dir() and not p.is_symlink()
                                    and not any(p.iterdir()))
                    if p.is_dir() and not p.is_symlink() and not is_empty_dir:
                        continue   # 非空目录由文件条目隐式创建
                    items.append((p, unique(f"{src.name}/{rel}"),
                                  p.is_dir() and not p.is_symlink()))
                if len(items) == before:
                    # 完全空的文件夹：也要留下空目录条目
                    items.append((src, unique(src.name), True))
                count += sum(1 for p in src.rglob("*") if p.is_file()) or 1
            elif src.exists():
                items.append((src, unique(rel_map.get(str(src)) or src.name), False))
                count += 1

        total = len(items)
        try:
            with py7zr.SevenZipFile(
                output, "w", filters=filters,
                password=password or None,
                header_encryption=bool(password),
            ) as zf:
                for i, (path, arc, _is_dir) in enumerate(items, 1):
                    zf.write(path, arcname=arc)
                    self._tick(job, i, total)
        except _ArchiveProblem:
            raise
        except Exception as exc:
            raise _ArchiveProblem(f"7Z 压缩失败：{exc}") from exc
        return count

    # ---------------------------------------------------------------- 解压
    def _extract(self, job: Job, preset: dict, output: Path,
                 src: Path | None = None) -> Result:
        src = src or job.primary_source
        strip_meta = bool(preset.get("strip_macos_meta", True))
        output.mkdir(parents=True, exist_ok=True)
        volume = _volume_info(src)
        if volume:
            base, number, _kind = volume
            if number != 1:
                return Result.failure(
                    f"这是分卷包的第 {number} 卷，请选择第一卷（{base}.001）后再解压。"
                )
            return self._extract_volumes(job, preset, output, src, base, strip_meta)
        with open(src, "rb") as fh:
            magic = fh.read(6)
        if magic == SEVENZ_MAGIC:
            count = self._extract_7z(job, src, output, strip_meta, preset)
        elif magic[:4] == RAR_MAGIC:
            count = self._extract_rar(job, src, output, strip_meta, preset)
        elif zipfile.is_zipfile(src):
            strip_root = self._should_strip(self._zip_names(src, strip_meta))
            count = self._extract_zip(job, src, output, strip_meta, strip_root,
                                      preset.get("password") or None)
        elif tarfile.is_tarfile(src):
            strip_root = self._should_strip(self._tar_names(src, strip_meta))
            count = self._extract_tar(job, src, output, strip_meta, strip_root)
        elif magic[:4] == ZSTD_MAGIC:
            if src.name.lower().endswith(".tar.zst") or _zstd_is_tar(src):
                names = self._zstd_tar_names(src, strip_meta)
                strip_root = self._should_strip(names)
                count = self._extract_tar_zst(job, src, output, strip_meta,
                                              strip_root)
            else:
                count = self._extract_stream(job, src, output, "zst")
        elif src.suffix.lower() == ".br":
            count = self._extract_stream(job, src, output, "br")
        elif magic[:4] == LZ4_MAGIC:
            count = self._extract_stream(job, src, output, "lz4")
        elif magic[:2] == b"\x1f\x8b":
            count = self._extract_stream(job, src, output, "gz")
        elif magic[:6] == b"\xfd7zXZ\x00":
            count = self._extract_stream(job, src, output, "xz")
        elif magic[:3] == b"BZh":
            count = self._extract_stream(job, src, output, "bz2")
        else:
            return Result.failure(
                "无法识别的压缩包格式（支持 ZIP / 7Z / RAR / TAR / TAR.GZ / "
                "TAR.XZ / TAR.BZ2 / TAR.ZST / GZ / XZ / BZ2 / ZST / BR / LZ4）。"
            )
        if count == 0:
            return Result.failure("压缩包内没有可解压的文件。")
        return Result.success(output)

    def _extract_volumes(self, job: Job, preset: dict, dest: Path,
                         first: Path, base: str, strip_meta: bool) -> Result:
        """把 .001/.002… 顺序拼回完整归档，再复用普通解压流程。

        分卷本身只是字节切片，没有独立压缩头；缺卷时必须明确报错，不能
        把前半段当完整包去解，否则会得到“压缩包损坏”的误导原因。
        """
        width = len(first.name.rsplit(".", 1)[1])
        # 扫描同目录下所有同基名的分卷，按编号排序。不能只从 .001 往后找：
        # .001/.002/.004 这种中间缺卷若只拼前两卷，会得到“归档损坏”的假原因。
        found: list[tuple[int, Path]] = []
        for candidate in first.parent.iterdir():
            info = _volume_info(candidate)
            if (info and candidate.is_file()
                    and info[0].lower() == base.lower()):
                found.append((info[1], candidate))
        found.sort(key=lambda item: item[0])
        if not found:
            return Result.failure("找不到分卷包的第一卷，无法解压。")
        for expected, (number, _part) in enumerate(found, 1):
            if number != expected:
                return Result.failure(
                    f"分卷包缺少第 {expected} 卷（{base}.{expected:0{width}d}），"
                    "请补全后再解压。"
                )
        parts = [part for _number, part in found]
        if parts[0].name.lower() != first.name.lower():
            return Result.failure(
                f"这是分卷包的第 {first.name.rsplit('.', 1)[1]} 卷，"
                f"请选择第一卷（{parts[0].name}）后再解压。"
            )
        if len(parts) < 2:
            # 只有一卷：两种可能——整包本来就不到一卷（我们自己就不切分，用户
            # 手工改名即成这种），或分卷没传全。先当完整归档解，解不开再给
            # 「请补全 .002 之后的卷」的明确提示，而不是丢一个格式错误。
            with tempfile.TemporaryDirectory(prefix=".omniform-join-",
                                              dir=dest.parent) as td:
                joined = Path(td) / base
                shutil.copyfile(parts[0], joined)
                single = self._extract(job, preset, dest, joined)
            if single.ok:
                return single
            return Result.failure(
                "这只是一个分卷包的第 1 卷：同目录下没有 .002 及之后的卷，"
                "无法还原完整归档。若是分卷包请补全后续卷；若这份文件本就是"
                "完整归档，请检查它是否被截断或重命名过。",
                code="archive.volume_incomplete",
            )

        total = sum(p.stat().st_size for p in parts)
        if total > MAX_EXTRACT_BYTES:
            return Result.failure(
                f"分卷包合计 {total / 1024 / 1024:.0f} MB，超过解压输入上限 "
                f"{MAX_EXTRACT_MB} MB，已中止。"
            )
        with tempfile.TemporaryDirectory(prefix=".omniform-join-", dir=dest.parent) as td:
            joined = Path(td) / base
            job.progress = 0.03
            done = 0
            with open(joined, "wb") as wf:
                for part in parts:
                    with open(part, "rb") as rf:
                        while True:
                            chunk = rf.read(1 << 20)
                            if not chunk:
                                break
                            wf.write(chunk)
                            done += len(chunk)
                            if total:
                                job.progress = round(
                                    0.03 + 0.07 * min(1.0, done / total), 3
                                )
            return self._extract(job, preset, dest, joined)

    def _extract_stream(self, job: Job, src: Path, dest: Path, kind: str) -> int:
        """单文件流压缩包（.gz / .xz / .bz2 / .zst / .br / .lz4）：解成同名文件。"""
        name = src.name
        for suffix in (".gz", ".xz", ".bz2", ".zst", ".br", ".lz4"):
            if name.lower().endswith(suffix):
                name = name[: -len(suffix)]
                break
        name = name or "解压结果"

        target = dest / name
        if target.exists():
            stem, dot, ext = name.rpartition(".")
            i = 1
            while target.exists():
                new_name = f"{stem}-{i}.{ext}" if dot else f"{name}-{i}"
                target = dest / new_name
                i += 1

        total = src.stat().st_size or 1
        if kind == "br":
            brotli = _brotli()
            dec = brotli.Decompressor()
            try:
                with open(src, "rb") as raw, open(target, "wb") as raw_out:
                    wf = _GuardWriter(raw_out)
                    while True:
                        chunk = raw.read(1 << 20)
                        if not chunk:
                            break
                        out = dec.process(chunk)
                        if out:
                            wf.write(out)
                    if not dec.is_finished():
                        raise _ArchiveProblem("Brotli 数据不完整，解压失败。")
            except Exception:
                target.unlink(missing_ok=True)
                raise
            job.progress = 0.98
            return 1

        with open(src, "rb") as raw:
            counter = _CountingReader(
                raw, total, lambda p: setattr(job, "progress", round(p, 3))
            )
            # gzip 有 fileobj 参数；lzma / bz2 只接受位置参数（文件名或文件对象）
            if kind == "gz":
                reader = gzip.GzipFile(fileobj=counter, mode="rb")
            elif kind == "xz":
                reader = lzma.LZMAFile(counter, "rb")
            elif kind == "zst":
                zstd = _zstd()
                reader = zstd.open(counter, "rb")
            elif kind == "lz4":
                lz4 = _lz4()
                reader = lz4.open(counter, "rb")
            else:
                reader = bz2.BZ2File(counter, "rb")
            with reader as rf, open(target, "wb") as raw_out:
                wf = _GuardWriter(raw_out)
                try:
                    shutil.copyfileobj(rf, wf, 1 << 20)
                except Exception:
                    raw_out.close()
                    target.unlink(missing_ok=True)
                    raise
        job.progress = 0.98
        return 1

    # ---------------------------------------------------------------- 7Z
    def _extract_7z(self, job: Job, src: Path, dest: Path, strip_meta: bool,
                    preset: dict) -> int:
        """解压 7Z：先按本域统一规则筛条目（防穿越、剥 Mac 元数据），
        只把安全条目交给 py7zr，再按需剥离单顶层目录。"""
        py7zr = _py7zr()
        password = preset.get("password") or None
        entries: list[tuple[list[str], str, bool]] = []
        encrypted = False
        total_bytes = 0
        try:
            with py7zr.SevenZipFile(src, "r", password=password) as zf:
                encrypted = bool(zf.needs_password())
                for info in zf.list():
                    total_bytes += max(getattr(info, "uncompressed", 0) or 0, 0)
                    name = info.filename
                    if strip_meta and is_macos_junk(name):
                        continue
                    parts = safe_parts(name)
                    if parts is None:
                        print(f"[安全] 跳过可疑路径条目：{name}", file=sys.stderr)
                        continue
                    entries.append((parts, name, bool(info.is_directory)))
                self._guard_size(len(entries), total_bytes)
                if not entries:
                    return 0
                strip_root = self._should_strip([p for p, _, _ in entries])
                # py7zr 只提供整体抽取，没有逐条目回调，进度按阶段提示
                job.progress = 0.05
                zf.extract(path=dest, targets=[orig for _, orig, _ in entries])
                job.progress = 0.95
        except py7zr.exceptions.PasswordRequired as exc:
            if password:
                raise _ArchiveProblem("7Z 压缩包密码错误，无法解压。") from exc
            raise _ArchiveProblem(
                "该 7Z 压缩包已加密，请输入密码后再解压。"
            ) from exc
        except py7zr.exceptions.Bad7zFile as exc:
            if password:
                # 头部加密时，部分 py7zr 版本把“密码错误”表现为 Bad7zFile；
                # 不能直接断言文件损坏，否则用户会以为压缩包坏了。
                raise _ArchiveProblem(
                    "7Z 压缩包密码错误或压缩包损坏，无法解压。"
                ) from exc
            raise _ArchiveProblem(f"7Z 压缩包损坏或无法解析：{exc}") from exc
        except _ArchiveProblem:
            raise
        except Exception as exc:
            if encrypted:
                # 内容加密但密码不对时，底层表现为 LZMAError / CRC 校验失败
                raise _ArchiveProblem("7Z 压缩包密码错误或已加密，无法解压。") from exc
            if password:
                # 头部加密且密码不对时，打开阶段会抛底层解析异常
                raise _ArchiveProblem("7Z 压缩包密码错误或压缩包损坏，无法解压。") from exc
            raise _ArchiveProblem(f"7Z 解压失败：{exc}") from exc
        if strip_root:
            self._flatten_root(dest, entries[0][0][0])
        return sum(1 for _, _, is_dir in entries if not is_dir)

    # ---------------------------------------------------------------- RAR（只读）
    def _extract_rar(self, job: Job, src: Path, dest: Path, strip_meta: bool,
                     preset: dict) -> int:
        """解压 RAR：rarfile 只负责调外部后端，条目筛选/安全/剥顶层复用同一套规则。"""
        rarfile = _rarfile_mod()
        password = preset.get("password") or None
        selected: list[tuple[list[str], object, bool]] = []
        encrypted = False
        total_bytes = 0
        try:
            with rarfile.RarFile(src) as rf:
                if password:
                    rf.setpassword(password)
                encrypted = bool(rf.needs_password())
                infos = rf.infolist()
                # 头部加密且未给密码时 infolist 为空，不能误报为"空压缩包"
                if not infos and encrypted:
                    raise _ArchiveProblem("该 RAR 压缩包已加密，请输入密码后再解压。")
                for info in infos:
                    total_bytes += max(getattr(info, "file_size", 0) or 0, 0)
                    name = info.filename
                    if strip_meta and is_macos_junk(name):
                        continue
                    parts = safe_parts(name)
                    if parts is None:
                        print(f"[安全] 跳过可疑路径条目：{name}", file=sys.stderr)
                        continue
                    selected.append((parts, info, bool(info.is_dir())))
                self._guard_size(len(selected), total_bytes)
                if not selected:
                    return 0
                if encrypted and not password:
                    raise _ArchiveProblem("该 RAR 压缩包已加密，请输入密码后再解压。")
                strip_root = self._should_strip([p for p, _, _ in selected])
                # rarfile 同样没有逐条目回调，进度按阶段提示
                job.progress = 0.05
                rf.extractall(path=dest, members=[info for _, info, _ in selected],
                              pwd=password)
                job.progress = 0.95
        except _ArchiveProblem:
            raise
        except rarfile.RarCannotExec as exc:
            raise _ArchiveProblem(
                "未找到可用的 RAR 解压工具：请确认 tools/unrar/ 下存在 UnRAR，"
                "或安装 unrar / unar 并加入 PATH。",
                code="engine.unrar_missing",
            ) from exc
        except rarfile.PasswordRequired as exc:
            if password:
                raise _ArchiveProblem("RAR 压缩包密码错误，无法解压。") from exc
            raise _ArchiveProblem("该 RAR 压缩包已加密，请输入密码后再解压。") from exc
        except rarfile.RarWrongPassword as exc:
            raise _ArchiveProblem("RAR 压缩包密码错误，无法解压。") from exc
        except rarfile.BadRarFile as exc:
            if encrypted and password:
                raise _ArchiveProblem("RAR 压缩包密码错误，无法解压。") from exc
            if encrypted:
                raise _ArchiveProblem("该 RAR 压缩包已加密，请输入密码后再解压。") from exc
            raise _ArchiveProblem(f"RAR 压缩包损坏或无法解析：{exc}") from exc
        except rarfile.NeedFirstVolume as exc:
            raise _ArchiveProblem("这是分卷 RAR 的非首卷，请上传或选择第一个分卷（part1）。") from exc
        except rarfile.Error as exc:
            if encrypted and password:
                raise _ArchiveProblem("RAR 压缩包密码错误，无法解压。") from exc
            raise _ArchiveProblem(f"RAR 解压失败：{exc}") from exc
        if strip_root:
            self._flatten_root(dest, selected[0][0][0])
        return sum(1 for _, _, is_dir in selected if not is_dir)

    @staticmethod
    def _flatten_root(dest: Path, top: str) -> None:
        """单顶层目录自动剥离：把 dest/<top>/* 上移一层并删掉空壳。"""
        root = dest / top
        if not root.is_dir():
            return
        for child in list(root.iterdir()):
            target = dest / child.name
            if target.exists():
                continue
            shutil.move(str(child), str(target))
        try:
            root.rmdir()
        except OSError:
            pass

    def _zip_names(self, src: Path, strip_meta: bool) -> list[list[str]]:
        out: list[list[str]] = []
        with zipfile.ZipFile(src) as zf:
            for info in zf.infolist():
                name = decode_zip_name(info)
                if strip_meta and is_macos_junk(name):
                    continue
                parts = safe_parts(name)
                if parts:
                    out.append(parts)
        return out

    def _tar_names(self, src: Path, strip_meta: bool) -> list[list[str]]:
        out: list[list[str]] = []
        with tarfile.open(src, "r:*") as tf:
            for member in tf.getmembers():
                if strip_meta and is_macos_junk(member.name):
                    continue
                parts = safe_parts(member.name)
                if parts:
                    out.append(parts)
        return out

    def _zstd_tar_names(self, src: Path, strip_meta: bool) -> list[list[str]]:
        zstd = _zstd()
        out: list[list[str]] = []
        entries = 0
        total = 0
        with zstd.open(src, "rb") as zf:
            with tarfile.open(fileobj=zf, mode="r|") as tf:
                for member in tf:
                    entries += 1
                    if entries > MAX_EXTRACT_ENTRIES:
                        raise _ArchiveProblem(
                            f"压缩包条目超过上限 {MAX_EXTRACT_ENTRIES} 个，已中止。"
                        )
                    total += max(0, member.size)
                    if total > MAX_EXTRACT_BYTES:
                        raise _ArchiveProblem(
                            f"解压体积超过上限 {MAX_EXTRACT_MB} MB，"
                            "已中止（疑似压缩炸弹）。"
                        )
                    if strip_meta and is_macos_junk(member.name):
                        continue
                    parts = safe_parts(member.name)
                    if parts:
                        out.append(parts)
        return out

    @staticmethod
    def _should_strip(names: list[list[str]]) -> bool:
        """压缩包只有一个顶层目录时，解压时剥掉它（避免 包/同名/ 双层嵌套）。"""
        if not names:
            return False
        tops = {p[0] for p in names}
        return len(tops) == 1 and any(len(p) > 1 for p in names)

    def _extract_zip(self, job: Job, src: Path, dest: Path, strip_meta: bool,
                     strip_root: bool, password: str | bytes | None = None) -> int:
        count = 0
        dest_root = dest.resolve()
        pwd = password.encode("utf-8") if isinstance(password, str) else password
        # AES 加密条目在标准 zipfile 里无法解密，改用 pyzipper；普通 ZIP 仍走标准库
        with zipfile.ZipFile(src) as probe:
            uses_aes = any(i.compress_type == ZIP_AES_METHOD for i in probe.infolist())
        if uses_aes:
            pyzipper = _pyzipper()
            zf_ctx = pyzipper.AESZipFile(src)
        else:
            zf_ctx = zipfile.ZipFile(src)
        try:
            with zf_ctx as zf:
                if pwd:
                    zf.setpassword(pwd)
                infos = zf.infolist()
                self._guard_size(len(infos),
                                 sum(max(getattr(i, "file_size", 0), 0) for i in infos))
                written = 0
                for i, info in enumerate(infos, 1):
                    self._tick(job, i, len(infos))
                    name = decode_zip_name(info)
                    if strip_meta and is_macos_junk(name):
                        continue
                    parts = safe_parts(name)
                    if parts is None:
                        print(f"[安全] 跳过可疑路径条目：{name}", file=sys.stderr)
                        continue
                    if strip_root:
                        if len(parts) <= 1:
                            continue
                        parts = parts[1:]
                    target = dest.joinpath(*parts)
                    if not self._inside(dest_root, target):
                        continue
                    is_dir = name.endswith("/") or info.is_dir()
                    if is_dir:
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    mode = info.external_attr >> 16
                    if stat.S_ISLNK(mode):
                        self._restore_symlink(dest_root, target,
                                             zf.read(info).decode("utf-8", "replace"))
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(info) as rf, open(target, "wb") as wf:
                        while True:
                            chunk = rf.read(1 << 20)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > MAX_EXTRACT_BYTES:
                                raise _ArchiveProblem(
                                    f"解压体积超过上限 {MAX_EXTRACT_MB} MB，已中止"
                                    "（疑似压缩炸弹）。"
                                )
                            wf.write(chunk)
                    if os.name != "nt" and (mode & 0o777):
                        os.chmod(target, mode & 0o777)
                    count += 1
        except _ArchiveProblem:
            raise
        except RuntimeError as exc:
            msg = str(exc).lower()
            if "bad password" in msg:
                raise _ArchiveProblem("ZIP 压缩包密码错误，无法解压。") from exc
            if "password required" in msg or "encrypted" in msg:
                raise _ArchiveProblem("该 ZIP 压缩包已加密，请输入密码后再解压。") from exc
            raise _ArchiveProblem(f"ZIP 解压失败：{exc}") from exc
        except NotImplementedError as exc:
            raise _ArchiveProblem("该 ZIP 使用了不支持的加密或压缩方式，无法解压。") from exc
        except Exception as exc:
            raise _ArchiveProblem(f"ZIP 解压失败：{exc}") from exc
        return count

    def _extract_tar(self, job: Job, src: Path, dest: Path, strip_meta: bool,
                     strip_root: bool) -> int:
        count = 0
        dest_root = dest.resolve()
        with tarfile.open(src, "r:*") as tf:
            members = tf.getmembers()
            self._guard_size(len(members),
                             sum(max(getattr(m, "size", 0), 0) for m in members))
            written = 0
            for i, member in enumerate(members, 1):
                self._tick(job, i, len(members))
                name = member.name
                if strip_meta and is_macos_junk(name):
                    continue
                parts = safe_parts(name)
                if parts is None:
                    print(f"[安全] 跳过可疑路径条目：{name}", file=sys.stderr)
                    continue
                if strip_root:
                    if len(parts) <= 1:
                        continue
                    parts = parts[1:]
                target = dest.joinpath(*parts)
                if not self._inside(dest_root, target):
                    continue
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.issym():
                    self._restore_symlink(dest_root, target, member.linkname)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    f = tf.extractfile(member)
                    if f is None:
                        continue
                    with f, open(target, "wb") as wf:
                        while True:
                            chunk = f.read(1 << 20)
                            if not chunk:
                                break
                            written += len(chunk)
                            if written > MAX_EXTRACT_BYTES:
                                raise _ArchiveProblem(
                                    f"解压体积超过上限 {MAX_EXTRACT_MB} MB，已中止"
                                    "（疑似压缩炸弹）。"
                                )
                            wf.write(chunk)
                    if os.name != "nt" and member.mode:
                        os.chmod(target, member.mode & 0o777)
                    count += 1
        return count

    def _extract_tar_zst(self, job: Job, src: Path, dest: Path,
                         strip_meta: bool, strip_root: bool) -> int:
        """流式解压 tar.zst：Zstandard 解压 + tar 顺序读取，不回填中间 tar。"""
        zstd = _zstd()
        count = 0
        entries = 0
        written = 0
        dest_root = dest.resolve()
        with zstd.open(src, "rb") as zf:
            with tarfile.open(fileobj=zf, mode="r|") as tf:
                for member in tf:
                    entries += 1
                    if entries > MAX_EXTRACT_ENTRIES:
                        raise _ArchiveProblem(
                            f"压缩包条目超过上限 {MAX_EXTRACT_ENTRIES} 个，已中止。"
                        )
                    name = member.name
                    if strip_meta and is_macos_junk(name):
                        continue
                    parts = safe_parts(name)
                    if parts is None:
                        print(f"[安全] 跳过可疑路径条目：{name}", file=sys.stderr)
                        continue
                    if strip_root:
                        if len(parts) <= 1:
                            continue
                        parts = parts[1:]
                    target = dest.joinpath(*parts)
                    if not self._inside(dest_root, target):
                        continue
                    if member.isdir():
                        target.mkdir(parents=True, exist_ok=True)
                    elif member.issym():
                        self._restore_symlink(dest_root, target, member.linkname)
                    elif member.isfile():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        f = tf.extractfile(member)
                        if f is None:
                            continue
                        with f, open(target, "wb") as wf:
                            while True:
                                chunk = f.read(1 << 20)
                                if not chunk:
                                    break
                                written += len(chunk)
                                if written > MAX_EXTRACT_BYTES:
                                    raise _ArchiveProblem(
                                        f"解压体积超过上限 {MAX_EXTRACT_MB} MB，"
                                        "已中止（疑似压缩炸弹）。"
                                    )
                                wf.write(chunk)
                        if os.name != "nt" and member.mode:
                            os.chmod(target, member.mode & 0o777)
                        count += 1
                    job.progress = min(0.9, 0.2 + entries * 0.001)
        return count

    @staticmethod
    def _inside(root: Path, target: Path) -> bool:
        try:
            target.resolve().relative_to(root)
            return True
        except ValueError:
            return False

    @staticmethod
    def _restore_symlink(dest_root: Path, target: Path, link: str) -> None:
        # 只允许指向解压目录内部的相对链接；Windows 上不创建符号链接
        if os.name == "nt" or not link:
            return
        try:
            resolved = (target.parent / link).resolve()
            resolved.relative_to(dest_root)
        except (ValueError, OSError):
            return
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.symlink(link, target)
        except OSError:
            pass
