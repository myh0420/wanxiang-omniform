"""输出落盘与命名冲突处理。"""
from __future__ import annotations

import hashlib
import os
import shutil
import tempfile
import threading
import time
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

# 中转转换（如 PDF → docx → md）需要把中间产物关进临时目录，
# 但又不能改插件里每一条 plan_output 调用；用上下文变量做线程内覆盖。
_OUTPUT_DIR_OVERRIDE: ContextVar[Path | None] = ContextVar(
    "omniform_output_dir_override", default=None
)

# 「另存为」也走同一招：命令行给了产物名（--name），但每个插件、每个分支都是
# 自己调 plan_output(source, ext)，把名字逐个传下去要改几十处，还容易漏一处
# 就悄悄按源名落盘。改成线程内覆盖：队列在 worker 线程里 set，插件照旧调用。
_OUTPUT_NAME_OVERRIDE: ContextVar[str | None] = ContextVar(
    "omniform_output_name_override", default=None
)

_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.bz2", ".tar.zst", ".tgz", ".txz",
                     ".zip", ".7z", ".rar", ".tar",
                     ".gz", ".xz", ".bz2", ".zst", ".br", ".lz4")

# 按类型分目录时用的文件夹名（英文，跨平台不乱码）；域优先，扩展名兜底
_DOMAIN_FOLDERS = {
    "image": "images", "document": "documents", "media": "media",
    "data": "data", "archive": "archives", "subtitle": "subtitles",
    "font": "fonts",
}

_EXT_FOLDERS = {
    **{ext: "images" for ext in (
        "png jpg jpeg webp gif bmp tif tiff tga ppm pgm pcx dds jp2 jxl "
        "heic heif avif exr hdr ico").split()},
    **{ext: "documents" for ext in (
        "pdf docx doc docm pptx pptm odt ods odp rtf txt html htm md epub "
        "vsdx eml msg").split()},
    **{ext: "media" for ext in (
        "mp4 mkv mov avi wmv flv ts mxf m2ts webm mp3 wav flac aac m4a ogg "
        "opus wma aiff alac amr ac3 dts mka").split()},
    **{ext: "data" for ext in (
        "csv tsv json jsonl xlsx xlsm xls ods parquet orc dbf sqlite avro "
        "yaml yml toml ini properties xml").split()},
    **{ext: "archives" for ext in (
        "zip 7z tar tar.gz tgz tar.xz txz tar.bz2 tar.zst gz xz bz2 zst br "
        "lz4 rar").split()},
    **{ext: "subtitles" for ext in "srt vtt ass ttml sbv sami lrc".split()},
    **{ext: "fonts" for ext in "ttf otf woff woff2".split()},
}


def _archive_stem(name: str) -> str:
    """解压目录名：去掉复合压缩后缀，如 foo.tar.gz → foo。"""
    lower = name.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


class OutputStorage:
    # 输出目录规则：none 全平铺；date 按日期分目录；source 按源文件夹名分目录；
    # type 按格式域分目录（英文目录名，跨平台不乱码）
    SUBDIR_RULES = ("none", "date", "source", "type")
    # 同名处理：rename 自动加 -1/-2；overwrite 覆盖同名文件；skip 已有同名就整件跳过
    CONFLICT_RULES = ("rename", "overwrite", "skip")

    def __init__(self, default_dir: Path, subdirs: str = "none",
                 conflict: str = "rename") -> None:
        self.default_dir = default_dir
        self.default_dir.mkdir(parents=True, exist_ok=True)
        self.subdirs = subdirs if subdirs in self.SUBDIR_RULES else "none"
        self.conflict = conflict if conflict in self.CONFLICT_RULES else "rename"
        # 同一进程里的并发任务（Web 线程池）必须原子地“占住”输出名：
        # 只靠 exists() 检查会出现两个线程同时选中同一个文件名的竞态。
        self._reserve_lock = threading.Lock()
        self._reserved: set[Path] = set()
        # 输出名还要跨进程互斥（CLI 与 Web 同时写一个目录）：
        # 每个候选名对应一个 OS 文件锁，进程退出时锁自动释放。
        self._lock_handles: dict[Path, int] = {}
        self._lock_disabled = False

    @staticmethod
    def _reserve_key(path: Path) -> Path:
        return Path(path).expanduser().absolute()

    @staticmethod
    def _lock_path(candidate: Path) -> Path:
        digest = hashlib.sha1(
            str(OutputStorage._reserve_key(candidate)).encode("utf-8")
        ).hexdigest()[:16]
        return candidate.parent / ".omniform-locks" / f"{digest}.lock"

    def _try_lock_candidate(self, candidate: Path) -> int | None | bool:
        """尝试对候选名加 OS 锁。

        返回文件描述符表示成功；None 表示本机文件系统不支持锁、退回同进程预约；
        False 表示别的进程已经占住这个名字。
        """
        if self._lock_disabled:
            return None
        lock_file = self._lock_path(candidate)
        try:
            lock_file.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
        except OSError:
            # 输出目录可写但锁文件建不了：不要让转换因此失败，退回同进程预约
            self._lock_disabled = True
            return None
        try:
            if os.fstat(fd).st_size == 0:
                os.write(fd, b"\0")
            os.lseek(fd, 0, os.SEEK_SET)
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except OSError:
            os.close(fd)
            return False

    def _release_handle(self, key: Path) -> None:
        fd = self._lock_handles.pop(key, None)
        if fd is None:
            return
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            try:
                os.close(fd)
            except OSError:
                pass

    def set_default_dir(self, path: Path) -> Path:
        """切换输出目录（设置页用）：先建目录验证可写，失败抛 OSError。"""
        path = Path(path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".omniform_write_test"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        self.default_dir = path
        return path

    # 进程被杀（Ctrl+C、任务管理器、测试超时）时 finally 不会执行，会留下空目录。
    # 超过这个年龄的 route-* 一定不属于任何在跑的任务，可以安全回收。
    STALE_ROUTE_SECONDS = 6 * 3600

    def create_work_dir(self) -> Path:
        """为多跳转换建临时目录，放在输出盘内，避免落 C 盘、也方便原子移动。"""
        base = self.default_dir / ".route-tmp"
        base.mkdir(parents=True, exist_ok=True)
        self._sweep_stale_route_dirs(base)
        return Path(tempfile.mkdtemp(prefix="route-", dir=str(base)))

    def _sweep_stale_route_dirs(self, base: Path) -> None:
        """顺手收掉进程被强杀留下的陈旧临时目录。

        只按年龄判断（默认 6 小时），不看“是否为空”：空目录也可能是某个
        正在跑的任务在两步之间腾空的那一刻，误删会让它的产物 move 失败。
        回收失败一律忽略——这是打扫，不是主线工作。
        """
        cutoff = time.time() - self.STALE_ROUTE_SECONDS
        try:
            entries = list(base.glob("route-*"))
        except OSError:
            return
        for entry in entries:
            try:
                if not entry.is_dir() or entry.stat().st_mtime > cutoff:
                    continue
                shutil.rmtree(entry, ignore_errors=True)
            except OSError:
                continue

    @contextmanager
    def use_output_dir(self, path: Path):
        """临时把 plan_output/plan_output_dir 的落点改到指定目录。"""
        token = _OUTPUT_DIR_OVERRIDE.set(Path(path))
        try:
            yield
        finally:
            _OUTPUT_DIR_OVERRIDE.reset(token)

    @contextmanager
    def use_output_name(self, name: str | None):
        """临时把产物主名固定成 name（不含扩展名）；None 时不覆盖。"""
        if not name:
            yield
            return
        token = _OUTPUT_NAME_OVERRIDE.set(str(name))
        try:
            yield
        finally:
            _OUTPUT_NAME_OVERRIDE.reset(token)

    def set_rules(self, subdirs: str | None = None,
                  conflict: str | None = None) -> None:
        """设置页改规则后热更新，不必重启服务。"""
        if subdirs in self.SUBDIR_RULES:
            self.subdirs = subdirs
        if conflict in self.CONFLICT_RULES:
            self.conflict = conflict

    def _rule_dir(self, directory: Path, source: Path,
                  category: str, target_ext: str) -> Path:
        """按规则给输出目录加一层子目录；规则为 none 时原样返回。

        规则只在「没有显式指定输出目录」时生效：插件自己给了 out_dir，
        说明它清楚该往哪放（如转图分目录），不该再套一层。
        """
        if self.subdirs == "none":
            return directory
        try:
            if self.subdirs == "date":
                return directory / time.strftime("%Y-%m-%d")
            if self.subdirs == "source":
                parent = Path(source).parent
                name = parent.name or parent.drive.strip(":\\/") or "root"
                return directory / name
            if self.subdirs == "type":
                folder = _DOMAIN_FOLDERS.get(str(category or "")) \
                    or _EXT_FOLDERS.get(target_ext.lower().lstrip("."), "other")
                return directory / folder
        except OSError:
            return directory
        return directory

    @staticmethod
    def _target_name(source: Path, target_ext: str, name: str | None) -> str:
        """产物主名：显式给了 name 就用它，压缩类要先把双扩展名剥掉。"""
        if name:
            return name
        override = _OUTPUT_NAME_OVERRIDE.get()
        if override:
            return override
        if target_ext.lower() in ("tar.gz", "tar.xz", "tar.bz2", "tar.zst"):
            return _archive_stem(source.name) or source.stem
        return source.stem

    def _plan_directory(self, source: Path, out_dir: Path | None,
                        category: str, target_ext: str) -> Path:
        directory = out_dir or _OUTPUT_DIR_OVERRIDE.get() or self.default_dir
        if not out_dir and _OUTPUT_DIR_OVERRIDE.get() is None:
            directory = self._rule_dir(directory, source, category, target_ext)
        return directory

    def skip_target(self, source: Path, target_ext: str,
                    out_dir: Path | None = None, name: str | None = None,
                    category: str = "") -> Path | None:
        """跳过模式预判：按当前命名规则算出目标名，已经有同名的就不再转换。

        命中返回那个已存在的路径（队列据此把任务记成「跳过」并指向现成文件），
        没命中返回 None 让正常流程继续。判断口径与 plan_output 一致，但**不带
        -1/-2 分支**——跳过就是跳过，不该另造一个新名字。

        只对文件产物生效：目录产物永远改名（覆盖一个已有文件夹等于毁掉里面）。
        进程内已预约的同名也算命中：另一个任务正要写它，这里再写就是抢。
        """
        if self.conflict != "skip":
            return None
        if Path(source).is_dir():       # 目录产物永远改名：跳过一个文件夹等于跳过整批内容
            return None
        directory = self._plan_directory(source, out_dir, category, target_ext)
        stem = self._target_name(source, target_ext, name)
        candidate = Path(directory) / f"{stem}.{target_ext}"
        with self._reserve_lock:
            key = self._reserve_key(candidate)
            if candidate.exists() or key in self._reserved:
                return candidate
        return None

    def plan_output(self, source: Path, target_ext: str,
                    out_dir: Path | None = None,
                    name: str | None = None,
                    category: str = "") -> Path:
        """生成输出路径；同名按冲突策略处理（默认自动加 -1、-2，不覆盖）。

        name：显式指定输出文件名（不含扩展名），用于压缩包命名。
        category：格式域，仅在「按类型分目录」规则下用得到。
        跳过模式（skip）在这里等价于改名：不覆盖任何已有文件。真正的「整件跳过」
        由队列在动手前判定（见 skip_target），走到这里说明目标名本来就空着。
        """
        directory = self._plan_directory(source, out_dir, category, target_ext)
        directory.mkdir(parents=True, exist_ok=True)
        stem = self._target_name(source, target_ext, name)
        with self._reserve_lock:
            candidate = directory / f"{stem}.{target_ext}"
            if self.conflict == "overwrite":
                self._drop_existing_locked(candidate)
            if self._available_locked(candidate):
                return candidate
            i = 1
            while True:
                candidate = directory / f"{stem}-{i}.{target_ext}"
                if self.conflict == "overwrite":
                    self._drop_existing_locked(candidate)
                if self._available_locked(candidate):
                    return candidate
                i += 1

    @staticmethod
    def _drop_existing_locked(candidate: Path) -> None:
        """覆盖模式下先删同名文件；删不掉（被占用）就走改名分支。"""
        try:
            if candidate.is_file() or candidate.is_symlink():
                candidate.unlink()
        except OSError:
            pass

    def _available_locked(self, candidate: Path) -> bool:
        """锁内调用：磁盘不存在、同进程未预约，且能拿到跨进程文件锁。

        拿到锁就同时登记进程内预约；调用方不需要再 add 一次，避免两套状态不同步。
        """
        key = self._reserve_key(candidate)
        if candidate.exists() or key in self._reserved:
            return False
        handle = self._try_lock_candidate(candidate)
        if handle is False:
            return False
        self._reserved.add(key)
        if isinstance(handle, int):
            self._lock_handles[key] = handle
        return True

    def release_reservation(self, path: Path | None) -> None:
        """转换结束（成功或失败）后释放输出名，允许后续任务复用。"""
        if path is None:
            return
        with self._reserve_lock:
            key = self._reserve_key(path)
            self._reserved.discard(key)
            self._release_handle(key)

    def plan_output_dir(self, source: Path,
                        out_dir: Path | None = None,
                        suffix: str = "",
                        category: str = "") -> Path:
        """解压/拆分类输出目录：同名自动加 -1、-2，不覆盖已有目录。

        suffix：给目录名加后缀（如 PDF 拆分用 -split、逐页转图用 -pages）。
        目录产物永远走改名分支：覆盖一个已有文件夹等于毁掉里面的东西。
        """
        directory = out_dir or _OUTPUT_DIR_OVERRIDE.get() or self.default_dir
        if not out_dir and _OUTPUT_DIR_OVERRIDE.get() is None:
            directory = self._rule_dir(directory, source, category, "")
        directory.mkdir(parents=True, exist_ok=True)
        stem = _archive_stem(source.name) + suffix
        with self._reserve_lock:
            candidate = directory / stem
            if self._available_locked(candidate):
                return candidate
            i = 1
            while True:
                candidate = directory / f"{stem}-{i}"
                if self._available_locked(candidate):
                    return candidate
                i += 1


# 模块级别名：设置页与接口层校验用得到，单一来源仍是类属性
CONFLICT_RULES = OutputStorage.CONFLICT_RULES
