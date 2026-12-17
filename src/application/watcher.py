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
        # 失败重试：路径 -> (指纹, 已失败次数, 下次可尝试的 epoch 秒)
        # 不把失败写进 _known，避免一次临时失败就永久跳过。
        self._retry: dict[Path, tuple[tuple[int, int], int, float]] = {}

        saved = {} if include_existing else self._load_state()
        if saved:
            self._known = saved
        elif self._retry:
            # 状态文件里只有失败重试记录：这些文件还没处理成功，
            # 不能走“首次运行把现有文件记为已处理”的分支。
            pass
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
            failed = raw.get("__failed__", {}) if isinstance(raw, dict) else {}
            for rel, value in raw.items():
                if rel == "__failed__":
                    continue
                if isinstance(value, list) and len(value) == 2:
                    out[(self.root / rel).resolve()] = (int(value[0]), int(value[1]))
            if isinstance(failed, dict):
                for rel, value in failed.items():
                    if isinstance(value, list) and len(value) == 4:
                        self._retry[(self.root / rel).resolve()] = (
                            (int(value[0]), int(value[1])),
                            int(value[2]),
                            float(value[3]),
                        )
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
        failed = {}
        for path, (fp, attempts, next_at) in self._retry.items():
            try:
                failed[str(path.relative_to(self.root))] = [
                    fp[0], fp[1], attempts, next_at,
                ]
            except ValueError:
                continue
        if failed:
            rel["__failed__"] = failed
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
                self._retry.pop(path, None)
                continue
            previous = self._pending.get(path)
            if previous is not None and previous[0] == fp:
                if now - previous[1] >= self.settle:
                    ready.append(path)
            else:
                self._pending[path] = (fp, now)
                # 文件被改动后，旧的失败计数不再适用
                retry = self._retry.get(path)
                if retry is not None and retry[0] != fp:
                    self._retry.pop(path, None)
        for path in list(self._pending):
            if path not in current:
                self._pending.pop(path, None)
        for path in list(self._retry):
            if path not in current:
                self._retry.pop(path, None)

        # 退避期内不返回；到点后重新交给调用方尝试
        now_epoch = time.time()
        due: list[Path] = []
        for path in sorted(ready):
            retry = self._retry.get(path)
            if retry is not None and retry[0] == current[path] and now_epoch < retry[2]:
                continue
            due.append(path)
        return due

    def mark_processed(self, path: Path) -> None:
        """转换成功（或确认无需再处理）后记为已见，清掉失败重试记录。"""
        p = Path(path).resolve()
        fp = self._fingerprint(p)
        if fp is not None:
            self._known[p] = fp
            self._retry.pop(p, None)
            self._save_state()

    def mark_failed(self, path: Path, *, max_retries: int = 3,
                    base_delay: float = 5.0,
                    max_delay: float = 300.0) -> float:
        """记录一次失败并安排指数退避重试。

        返回下次重试等待秒数；返回 -1 表示达到上限，已放弃并记为已见。
        文件指纹变化会重新计数，失败状态写入状态文件，重启后仍然有效。
        """
        p = Path(path).resolve()
        fp = self._fingerprint(p)
        if fp is None:
            self._retry.pop(p, None)
            return 0.0
        previous = self._retry.get(p)
        attempts = previous[1] + 1 if previous and previous[0] == fp else 1
        if attempts > max(0, int(max_retries)):
            self._known[p] = fp
            self._retry.pop(p, None)
            self._save_state()
            return -1.0
        delay = min(max(0.0, float(max_delay)),
                    max(0.0, float(base_delay)) * (2 ** (attempts - 1)))
        self._retry[p] = (fp, attempts, time.time() + delay)
        self._save_state()
        return delay
