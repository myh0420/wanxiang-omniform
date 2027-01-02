"""为分发包准备外部引擎（FFmpeg / UnRAR）。

为什么要这个脚本：CI 里 `tools/` 是空的（`.gitignore` 排除了二进制），
手动打包时是本机预先放好 FFmpeg 才得到 192 MB 的安装包。发版流水线如果
不补这一步，自动打出来的包会比手动包少掉音视频引擎，用户装上后
「音视频转换不可用」——包能装、功能残缺，最难被发现的那种问题。

  python scripts/fetch_tools.py            # 当前平台，已就绪则跳过
  python scripts/fetch_tools.py --force    # 强制重下
  python scripts/fetch_tools.py --check    # 只报告状态，缺则退出码 1

平台口径：
- Windows：FFmpeg 取 gyan.dev essentials，UnRAR 取 rarlab 自解压包（需 7-Zip）；
- Linux：FFmpeg 取 johnvansickle 静态构建，UnRAR 取 rarlab 官方便携包；
- macOS：官方没有可信的 arm64 静态 FFmpeg，分发包不自带，用户在终端
  `brew install ffmpeg` 后由 PATH 回退生效（README 有说明）。这里只做探测。
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TOOLS = ROOT / "tools"

# 官方渠道，见 tools/README.md。URL 变了就改这里，别在 workflow 里散着写。
FFMPEG_WIN = "https://www.gyan.dev/ffmpeg/builds/ffmpeg-release-essentials.zip"
FFMPEG_LINUX = ("https://johnvansickle.com/ffmpeg/releases/"
                "ffmpeg-release-amd64-static.tar.xz")
# johnvansickle 是主源，但它会整站回 0 字节（2026-12-25 撞过一次：Linux 打包
# 步骤拿到 0 字节文件，tarfile 报「不是 gzip 文件」，整单发布卡住）。备用源
# 取 BtbN/FFmpeg-Builds 的 GPL 静态包：同样是 GPLv3、同样带 ffmpeg + ffprobe，
# 只是目录是 <root>/bin/。它 release tag 固定叫 latest、版本号会漂，名字对不上
# 就是 404，跳过继续找下一个，不影响主源。
FFMPEG_LINUX_FALLBACKS = (
    ("BtbN n9.1",
     "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
     "ffmpeg-n9.1-latest-linux64-gpl-9.1.tar.xz"),
    ("BtbN n8.1",
     "https://github.com/BtbN/FFmpeg-Builds/releases/download/latest/"
     "ffmpeg-n8.1-latest-linux64-gpl-8.1.tar.xz"),
)
UNRAR_WIN = "https://www.rarlab.com/rar/unrarw64.exe"
UNRAR_LINUX = "https://www.rarlab.com/rar/rarlinux-x64-712.tar.gz"

UA = "OmniForm-Tools/1.0"

# 服务器把错误页当文件发是常见故障：这些开头说明拿到的不是压缩包。
_NOT_ARCHIVE_PREFIXES = (b"<!doctype", b"<html", b"<?xml", b'{"')


def _exe(name: str) -> str:
    return f"{name}.exe" if sys.platform.startswith("win") else name


def _unrar_name() -> str:
    """rarlab 的 Windows 包叫 UnRAR.exe，Linux 包里是小写 unrar。"""
    return "UnRAR.exe" if sys.platform.startswith("win") else "unrar"


class DownloadRejected(RuntimeError):
    """下到的东西不是可用文件：空响应、错误页、被截断，或几次重试都失败。"""


def _check_payload(dest: Path, expected: int | None = None) -> int:
    """确认落盘的是个像样的文件，返回字节数。"""
    size = dest.stat().st_size
    if size == 0:
        raise DownloadRejected("服务器返回 0 字节")
    if expected is not None and size != expected:
        raise DownloadRejected(f"下载不完整：拿到 {size} 字节，应为 {expected} 字节")
    with dest.open("rb") as handle:
        head = handle.read(512).lower().lstrip()
    for prefix in _NOT_ARCHIVE_PREFIXES:
        if head.startswith(prefix):
            raise DownloadRejected(f"服务器返回的不是文件（开头 {head[:32]!r}）")
    return size


def _download(url: str, dest: Path, *, attempts: int = 3) -> None:
    """下载到 dest；空响应 / 错误页 / 截断都算失败，默认退避重试 3 次。

    旧实现只把响应抄进文件就往下走：源站回 0 字节就留下一个空文件，
    报错点被推到 `tarfile.open()` 那层（「不是 gzip/bzip2/lzma 文件」），
    真正的原因（下到的是空的）已经看不见了。现在当场报出来并重试。
    """
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        if attempt > 1:
            print(f"  重试第 {attempt} 次（{2 * (attempt - 1)} 秒后）")
            time.sleep(2 * (attempt - 1))
        print(f"下载 {url}")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=900) as resp:
                declared = resp.headers.get("Content-Length", "")
                with dest.open("wb") as out:
                    shutil.copyfileobj(resp, out, 1024 * 256)
            expected = int(declared) if declared.isdigit() else None
            size = _check_payload(dest, expected) / 1024 / 1024
            print(f"  已保存 {dest.name}（{size:.1f} MB）")
            return
        except DownloadRejected as exc:
            last = exc
            print(f"  失败：{exc}")
        except (urllib.error.URLError, OSError) as exc:
            last = exc
            print(f"  失败：{exc}")
        dest.unlink(missing_ok=True)
    raise DownloadRejected(f"{last}")


def _download_any(sources: tuple[tuple[str, str], ...] | list[tuple[str, str]],
                  dest: Path, what: str = "文件") -> str:
    """按顺序试多个源，返回成功的那个源名；全失败时把所有原因一起报出来。"""
    errors: list[str] = []
    for label, url in sources:
        try:
            _download(url, dest)
            if errors:
                print(f"  已切到备用源：{label}")
            return label
        except DownloadRejected as exc:
            errors.append(f"{label}：{exc}")
    raise SystemExit(f"{what}所有下载源都失败：\n  " + "\n  ".join(errors))



def _find(root: Path, name: str) -> Path | None:
    hits = sorted(root.rglob(name))
    return hits[0] if hits else None


def engine_sizes(target: Path, names: tuple[str, ...]) -> str:
    """引擎体积写成一行：日志和 SOURCE.txt 共用，包变大时不用再靠猜。"""
    parts = []
    for name in names:
        path = target / name
        if path.is_file():
            parts.append(f"{name} {path.stat().st_size / (1024 * 1024):.1f} MB")
    return "、".join(parts) if parts else "（没有二进制）"


def write_source(target: Path, label: str, names: tuple[str, ...]) -> str:
    """把「从哪个源下的、多大」写进 tools/<引擎>/SOURCE.txt，随包带走。

    主源抖动时会回退到 BtbN 的 GPL 构建，解出的二进制明显更大——1.66.5 的三个
    Linux 包因此各胖约 27%（277→352、239→305、299→380 MB），当时只能翻 CI 日志的
    下载行才看出来。把来源与体积留在包里，事后一条 cat 就能答。
    """
    summary = engine_sizes(target, names)
    text = (f"来源：{label}\n体积：{summary}\n"
            f"下载时间：{time.strftime('%Y-%m-%d %H:%M:%S')}\n")
    try:
        (target / "SOURCE.txt").write_text(text, encoding="utf-8")
    except OSError as exc:
        print(f"  写入 SOURCE.txt 失败（不影响打包）：{exc}")
    return summary


def _runs(exe: Path, flag: str = "-version") -> bool:
    try:
        proc = subprocess.run([str(exe), flag], capture_output=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0


def _ffmpeg_ready(path: Path) -> bool:
    if not path.is_file():
        return False
    if not sys.platform.startswith("win") and not os.access(path, os.X_OK):
        return False
    return _runs(path)


def status() -> dict[str, bool]:
    ffmpeg = TOOLS / "ffmpeg" / _exe("ffmpeg")
    ffprobe = TOOLS / "ffmpeg" / _exe("ffprobe")
    unrar = TOOLS / "unrar" / _unrar_name()
    ffmpeg_ok = _ffmpeg_ready(ffmpeg) and ffprobe.is_file()
    if not ffmpeg_ok and sys.platform == "darwin":
        # macOS 分发包不带引擎，认 PATH 里的 brew 版
        found = shutil.which("ffmpeg")
        ffmpeg_ok = bool(found) and _runs(Path(found))
    unrar_ok = unrar.is_file() and _runs(unrar, "-?")
    if not unrar_ok and sys.platform == "darwin":
        found = shutil.which("unrar")
        unrar_ok = bool(found)
    return {"ffmpeg": ffmpeg_ok, "unrar": unrar_ok}


_SKIP_DIR_PARTS = {"man", "man1", "docs", "doc", "include", "share"}


def _tar_pick(archive: Path, wanted: set[str]) -> dict[str, tarfile.TarInfo]:
    """按文件名挑归档里的文件，同名取路径最浅的那份。

    不写死目录层数：johnvansickle 的静态包是 `<root>/ffmpeg`（两层），BtbN
    的备用包是 `<root>/bin/ffmpeg`（三层），而两家的许可证都在 `<root>/` 下。
    写死层数会让备用源「明明下到了却挑不出来」，等于白加了兜底。
    文档/manpage 目录里的同名项跳过，别把 `ffmpeg.1` 之类当二进制。
    """
    found: dict[str, list[tarfile.TarInfo]] = {}
    with tarfile.open(archive) as tar:
        for member in tar.getmembers():
            if not member.isfile():
                continue
            parts = Path(member.name).parts
            if len(parts) < 2 or parts[-1] not in wanted:
                continue
            if _SKIP_DIR_PARTS & {part.lower() for part in parts[:-1]}:
                continue
            found.setdefault(parts[-1], []).append(member)
    return {name: min(items, key=lambda m: (len(Path(m.name).parts), m.name))
            for name, items in found.items()}



def _extract_tar(archive: Path, wanted: set[str], target: Path,
                 executable: set[str], licenses: tuple[str, ...]) -> None:
    # 许可证也要一起挑：只按 wanted 选的话，tar 里明明有 GPLv3.txt 也取不到，
    # 打出来的包就是「分发但没带许可证」——测试 test_fetch_tools 抓过这个洞。
    picked = _tar_pick(archive, wanted | set(licenses))
    missing = wanted - set(picked)
    if missing:
        raise SystemExit(f"{archive.name} 里缺少 {sorted(missing)}")
    target.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive) as tar:
        for name, member in picked.items():
            source = tar.extractfile(member)
            if source is None:
                raise SystemExit(f"{archive.name} 里 {member.name} 无法读取")
            dest = target / name
            with source, dest.open("wb") as out:
                shutil.copyfileobj(source, out)
            if name in executable:
                os.chmod(dest, 0o755)
        # 许可证必须随包走，缺了就等于违规分发
        for name in licenses:
            member = picked.get(name)
            if member is None:
                continue
            source = tar.extractfile(member)
            if source is None:
                continue
            with source, (target / name).open("wb") as out:
                shutil.copyfileobj(source, out)


def fetch_ffmpeg(force: bool) -> None:
    target = TOOLS / "ffmpeg"
    if status()["ffmpeg"] and not force:
        print("FFmpeg 已就绪，跳过")
        return
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        if sys.platform.startswith("win"):
            label = "gyan.dev essentials"
            archive = tmp_dir / "ffmpeg.zip"
            _download(FFMPEG_WIN, archive)
            with zipfile.ZipFile(archive) as zf:
                zf.extractall(tmp_dir / "x")
            exe = _find(tmp_dir / "x", "ffmpeg.exe")
            if exe is None:
                raise SystemExit("FFmpeg 压缩包里没找到 ffmpeg.exe")
            target.mkdir(parents=True, exist_ok=True)
            for name in ("ffmpeg.exe", "ffprobe.exe"):
                src = exe.parent / name
                if not src.is_file():
                    raise SystemExit(f"FFmpeg 压缩包里缺 {name}")
                shutil.copy2(src, target / name)
            license_src = _find(tmp_dir / "x", "LICENSE")
            if license_src is None:
                raise SystemExit("FFmpeg 压缩包里没找到 LICENSE")
            shutil.copy2(license_src, target / "LICENSE")
        else:
            archive = tmp_dir / "ffmpeg.tar.xz"
            sources = [("johnvansickle", FFMPEG_LINUX), *FFMPEG_LINUX_FALLBACKS]
            label = _download_any(sources, archive, "Linux FFmpeg 静态包")
            _extract_tar(archive, {"ffmpeg", "ffprobe"},
                         target, {"ffmpeg", "ffprobe"},
                         ("GPLv3.txt", "LICENSE", "LICENSE.txt", "README.txt"))
    if not status()["ffmpeg"]:
        raise SystemExit("FFmpeg 放进 tools/ffmpeg 后仍无法运行")
    summary = write_source(target, label, ("ffmpeg", "ffprobe"))
    print("FFmpeg 就绪：", target)
    print(f"FFmpeg 来源：{label}；体积：{summary}")


def _extract_with_7z(archive: Path, dest: Path) -> bool:
    seven = shutil.which("7z") or shutil.which("7za")
    if not seven:
        for candidate in (r"C:\Program Files\7-Zip\7z.exe",
                          r"C:\Program Files (x86)\7-Zip\7z.exe"):
            if Path(candidate).is_file():
                seven = candidate
                break
    if not seven:
        return False
    proc = subprocess.run([seven, "x", "-y", f"-o{dest}", str(archive)],
                          capture_output=True, text=True, errors="replace")
    return proc.returncode == 0


def _purge_windows_unrar(target: Path) -> None:
    """非 Windows 构建机上清掉仓库自带的 UnRAR.exe。

    仓库为了 Windows 免依赖 7-Zip 收录了 `tools/unrar/UnRAR.exe`，CI 的
    Linux runner checkout 后它就在那儿。不删就会被打进 Linux 包：多 550 KB
    无用 PE 文件，设置页还会把它报成「UnRAR 就绪」（1.43.11 真踩过）。
    """
    if sys.platform.startswith("win"):
        return
    stale = target / "UnRAR.exe"
    if stale.is_file():
        stale.unlink()
        print("  已移除仓库自带的 UnRAR.exe（Windows 二进制，不进 Linux 包）")


def fetch_unrar(force: bool) -> None:
    target = TOOLS / "unrar"
    if status()["unrar"] and not force:
        print("UnRAR 已就绪，跳过")
        return
    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        if sys.platform.startswith("win"):
            archive = tmp_dir / "unrarw64.exe"
            _download(UNRAR_WIN, archive)
            if not _extract_with_7z(archive, tmp_dir / "x"):
                raise SystemExit("解 UnRAR 自解压包失败（需要 7-Zip）")
            exe = _find(tmp_dir / "x", "UnRAR.exe")
            if exe is None:
                raise SystemExit("UnRAR 包里没找到 UnRAR.exe")
            target.mkdir(parents=True, exist_ok=True)
            shutil.copy2(exe, target / "UnRAR.exe")
            for name in ("license.txt", "readme.txt", "rar.txt"):
                src = exe.parent / name
                if src.is_file():
                    shutil.copy2(src, target / name)
        else:
            archive = tmp_dir / "unrar.tar.gz"
            _download(UNRAR_LINUX, archive)
            _extract_tar(archive,
                         {"unrar", "license.txt", "readme.txt", "rar.txt"},
                         target, {"unrar"},
                         ("license.txt", "readme.txt", "rar.txt"))
    if not status()["unrar"]:
        raise SystemExit("UnRAR 放进 tools/unrar 后仍无法运行")
    print("UnRAR 就绪：", target)


def main() -> int:
    parser = argparse.ArgumentParser(description="准备分发包内的 FFmpeg / UnRAR")
    parser.add_argument("--force", action="store_true", help="已存在也重新下载")
    parser.add_argument("--check", action="store_true", help="只检查状态")
    args = parser.parse_args()

    state = status()
    print("当前状态：FFmpeg", "就绪" if state["ffmpeg"] else "缺失",
          "| UnRAR", "就绪" if state["unrar"] else "缺失")
    if args.check:
        return 0 if all(state.values()) else 1

    if sys.platform == "darwin":
        print("macOS 分发包不带 FFmpeg / UnRAR：终端执行 "
              "`brew install ffmpeg unrar` 后走 PATH 回退；仅打包时跳过。")
        return 0

    fetch_ffmpeg(args.force)
    _purge_windows_unrar(TOOLS / "unrar")
    fetch_unrar(args.force)
    final = status()
    print("完成：FFmpeg", "就绪" if final["ffmpeg"] else "缺失",
          "| UnRAR", "就绪" if final["unrar"] else "缺失")
    return 0 if all(final.values()) else 1


if __name__ == "__main__":
    os.environ.setdefault("PYTHONUTF8", "1")
    raise SystemExit(main())
