"""输出落盘与命名冲突处理。"""
from __future__ import annotations

from pathlib import Path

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

    def set_default_dir(self, path: Path) -> Path:
        """切换输出目录（设置页用）：先建目录验证可写，失败抛 OSError。"""
        path = Path(path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".omniform_write_test"
        probe.write_bytes(b"")
        probe.unlink(missing_ok=True)
        self.default_dir = path
        return path

    def plan_output(self, source: Path, target_ext: str,
                    out_dir: Path | None = None,
                    name: str | None = None) -> Path:
        """生成输出路径；同名自动加 -1、-2，不覆盖。

        name：显式指定输出文件名（不含扩展名），用于压缩包命名。
        """
        directory = out_dir or self.default_dir
        directory.mkdir(parents=True, exist_ok=True)
        if name:
            stem = name
        elif target_ext.lower() in ("tar.gz", "tar.xz"):
            stem = _archive_stem(source.name) or source.stem
        else:
            stem = source.stem
        candidate = directory / f"{stem}.{target_ext}"
        if not candidate.exists():
            return candidate
        i = 1
        while True:
            candidate = directory / f"{stem}-{i}.{target_ext}"
            if not candidate.exists():
                return candidate
            i += 1

    def plan_output_dir(self, source: Path,
                        out_dir: Path | None = None,
                        suffix: str = "") -> Path:
        """解压/拆分类输出目录：同名自动加 -1、-2，不覆盖已有目录。

        suffix：给目录名加后缀（如 PDF 拆分用 -split、逐页转图用 -pages）。
        """
        directory = out_dir or self.default_dir
        directory.mkdir(parents=True, exist_ok=True)
        stem = _archive_stem(source.name) + suffix
        candidate = directory / stem
        if not candidate.exists():
            return candidate
        i = 1
        while True:
            candidate = directory / f"{stem}-{i}"
            if not candidate.exists():
                return candidate
            i += 1
