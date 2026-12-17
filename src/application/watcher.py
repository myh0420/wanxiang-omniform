"""监听文件夹：发现新增或改动且已稳定的文件。

只做“发现”，不绑定具体转换器；CLI 拿到路径后按扩展名规则调用门面。
状态文件记录每个文件的 mtime/size，重启后不会把旧文件再转一遍。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

_HIDDEN_PREFIXES = (".", "~$")
_TEMP_SUFFIXES = (
    ".part", ".partial", ".tmp", ".temp", ".crdownload", ".download",
    ".omniform", ".swp",
)
_SKIP_DIRS = {".git", ".svn", "__pycache__", "node_modules"}


class FolderWatcher:
    """轮询一个目录，返回已经写完（连续两次指纹一致）的文件。"""

    def __init__(
        self,
        root: Path,
        *,
        recursive: bool = True,
        settle: float = 2.0,
        include_existing: bool = False,
        state_path: Path | None = None,
        ignore_dirs: tuple[Path, ...] = (),
    ) -> None:
        self.root = Path(root).expanduser().resolve()
        self.recursive = recursive
        self.settle = max(0.0, float(settle))
        self.state_path = Path(state_path).expanduser() if state_path else None
        self.ignore_dirs = tuple(Path(p).resolve() for p in ignore_dirs)
        self._known: dict[Path, tuple[int, int]] = {}
        self._pending: dict[Path, tuple[tuple[int, int], float]] = {}

        saved = {} if include_existing else self._load_state()
        if saved:
            self._known = saved
        elif not include_existing:
            # 第一次运行且没有状态文件：把现有文件记为已处理，避免启动即全量重转。
            for path in self._iter_files():
                fp = self._fingerprint(path)
                if fp is not None:
                    self._known[path] = fp
            if self._known:
                self._save_state()

    # ---------------------------------------------------------------- 文件遍历
    def _iter_files(self):
        if not self.root.is_dir():
            return
        for dirpath, dirnames, filenames in os.walk(self.root):
            current = Path(dirpath).resolve()
            if not self.recursive:
                dirnames[:] = []
                if current != self.root:
                    continue
            kept = []
            for name in dirnames:
                child = (current / name).resolve()
                if name.startswith(".") or name in _SKIP_DIRS:
                    continue
                if any(child == ignored or ignored in child.parents for ignored in self.ignore_dirs):
                    continue
                kept.append(name)
            dirnames[:] = kept
            for name in filenames:
                if name.startswith(_HIDDEN_PREFIXES) or name.lower().endswith(_TEMP_SUFFIXES):
                    continue
                path = current / name
                if path.is_file():
                    yield path

    @staticmethod
    def _fingerprint(path: Path) -> tuple[int, int] | None:
        try:
            st = path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    # ---------------------------------------------------------------- 状态文件
    def _state_key(self) -> str:
        return str(self.root)

    def _load_state(self) -> dict[Path, tuple[int, int]]:
        if self.state_path is None or not self.state_path.is_file():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            raw = data.get(self._state_key(), {})
            out: dict[Path, tuple[int, int]] = {}
            for rel, value in raw.items():
                if isinstance(value, list) and len(value) == 2:
                    out[(self.root / rel).resolve()] = (int(value[0]), int(value[1]))
            return out
        except (OSError, ValueError, TypeError):
            return {}

    def _save_state(self) -> None:
        if self.state_path is None:
            return
        data = {}
        if self.state_path.is_file():
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                data = {}
        rel = {}
        for path, fp in self._known.items():
            try:
                rel[str(path.relative_to(self.root))] = [fp[0], fp[1]]
            except ValueError:
                continue
        data[self._state_key()] = rel
        try:
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(self.state_path.suffix + ".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError:
            pass

    # ---------------------------------------------------------------- 轮询
    def poll(self) -> list[Path]:
        """返回本轮稳定可处理的文件；调用方处理完后不必再通知 watcher。"""
        now = time.monotonic()
        current: dict[Path, tuple[int, int]] = {}
        for path in self._iter_files():
            fp = self._fingerprint(path)
            if fp is not None:
                current[path] = fp

        ready: list[Path] = []
        for path, fp in current.items():
            if self._known.get(path) == fp:
                self._pending.pop(path, None)
                continue
            previous = self._pending.get(path)
            if previous is not None and previous[0] == fp:
                if now - previous[1] >= self.settle:
                    ready.append(path)
            else:
                self._pending[path] = (fp, now)
        for path in list(self._pending):
            if path not in current:
                self._pending.pop(path, None)

        return sorted(ready)

    def mark_processed(self, path: Path) -> None:
        """处理成功/失败后都记为已见，避免失败文件每轮反复重试。"""
        fp = self._fingerprint(path)
        if fp is not None:
            self._known[Path(path).resolve()] = fp
            self._save_state()
