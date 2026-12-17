"""输出落盘与命名冲突处理。"""
from __future__ import annotations

import tempfile
import threading
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

# 中转转换（如 PDF → docx → md）需要把中间产物关进临时目录，
# 但又不能改插件里每一条 plan_output 调用；用上下文变量做线程内覆盖。
_OUTPUT_DIR_OVERRIDE: ContextVar[Path | None] = ContextVar(
    "omniform_output_dir_override", default=None
)

_ARCHIVE_SUFFIXES = (".tar.gz", ".tar.xz", ".tar.bz2", ".tgz", ".txz",
                     ".zip", ".7z", ".rar", ".tar",
                     ".gz", ".xz", ".bz2")


def _archive_stem(name: str) -> str:
    """解压目录名：去掉复合压缩后缀，如 foo.tar.gz → foo。"""
    lower = name.lower()
    for suffix in _ARCHIVE_SUFFIXES:
        if lower.endswith(suffix):
            return name[: -len(suffix)]
    return Path(name).stem


class OutputStorage:
    def __init__(self, default_dir: Path) -> None:
        self.default_dir = default_dir
        self.default_dir.mkdir(parents=True, exist_ok=True)
        # 同一进程里的并发任务（Web 线程池）必须原子地“占住”输出名：
        # 只靠 exists() 检查会出现两个线程同时选中同一个文件名的竞态。
        self._reserve_lock = threading.Lock()
        self._reserved: set[Path] = set()

    @staticmethod
    def _reserve_key(path: Path) -> Path:
        return Path(path).expanduser().absolute()

    def set_default_dir(self, path: Path) -> Path:
        """切换输出目录（设置页用）：先建目录验证可写，失败抛 OSError。"""
        path = Path(path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".omniform_write_test"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        self.default_dir = path
        return path

    def create_work_dir(self) -> Path:
        """为多跳转换建临时目录，放在输出盘内，避免落 C 盘、也方便原子移动。"""
        base = self.default_dir / ".route-tmp"
        base.mkdir(parents=True, exist_ok=True)
        return Path(tempfile.mkdtemp(prefix="route-", dir=str(base)))

    @contextmanager
    def use_output_dir(self, path: Path):
        """临时把 plan_output/plan_output_dir 的落点改到指定目录。"""
        token = _OUTPUT_DIR_OVERRIDE.set(Path(path))
        try:
            yield
        finally:
            _OUTPUT_DIR_OVERRIDE.reset(token)

    def plan_output(self, source: Path, target_ext: str,
                    out_dir: Path | None = None,
                    name: str | None = None) -> Path:
        """生成输出路径；同名自动加 -1、-2，不覆盖。

        name：显式指定输出文件名（不含扩展名），用于压缩包命名。
        """
        directory = out_dir or _OUTPUT_DIR_OVERRIDE.get() or self.default_dir
        directory.mkdir(parents=True, exist_ok=True)
        if name:
            stem = name
        elif target_ext.lower() in ("tar.gz", "tar.xz"):
            stem = _archive_stem(source.name) or source.stem
        else:
            stem = source.stem
        with self._reserve_lock:
            candidate = directory / f"{stem}.{target_ext}"
            if self._available_locked(candidate):
                self._reserved.add(self._reserve_key(candidate))
                return candidate
            i = 1
            while True:
                candidate = directory / f"{stem}-{i}.{target_ext}"
                if self._available_locked(candidate):
                    self._reserved.add(self._reserve_key(candidate))
                    return candidate
                i += 1

    def _available_locked(self, candidate: Path) -> bool:
        """锁内调用：磁盘不存在，且没有被同进程的其它任务预约。"""
        return (not candidate.exists()
                and self._reserve_key(candidate) not in self._reserved)

    def release_reservation(self, path: Path | None) -> None:
        """转换结束（成功或失败）后释放输出名，允许后续任务复用。"""
        if path is None:
            return
        with self._reserve_lock:
            self._reserved.discard(self._reserve_key(path))

    def plan_output_dir(self, source: Path,
                        out_dir: Path | None = None,
                        suffix: str = "") -> Path:
        """解压/拆分类输出目录：同名自动加 -1、-2，不覆盖已有目录。

        suffix：给目录名加后缀（如 PDF 拆分用 -split、逐页转图用 -pages）。
        """
        directory = out_dir or _OUTPUT_DIR_OVERRIDE.get() or self.default_dir
        directory.mkdir(parents=True, exist_ok=True)
        stem = _archive_stem(source.name) + suffix
        with self._reserve_lock:
            candidate = directory / stem
            if self._available_locked(candidate):
                self._reserved.add(self._reserve_key(candidate))
                return candidate
            i = 1
            while True:
                candidate = directory / f"{stem}-{i}"
                if self._available_locked(candidate):
                    self._reserved.add(self._reserve_key(candidate))
                    return candidate
                i += 1
