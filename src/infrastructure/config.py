"""配置与预设持久化（JSON，落 E 盘工程内）。

两个入口会同时改这份文件：界面（常驻进程，配置在内存里缓存）和命令行
（每次一个新进程，读写同一份 data/config.json）。所以不能「读一次缓存到死」：
命令行刚存的预设，界面上的「预设」页得能看见；界面存设置时也不能拿旧内存
把命令行刚写的东西整个盖掉。做法是读时看文件戳（mtime+size）变了就重读，
写前先把磁盘上的外部改动合并进来，再落盘。
"""
from __future__ import annotations

import json
import threading
from pathlib import Path


class ConfigStore:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._data = self._load()
        self._stamp = self._file_stamp()

    def _load(self) -> dict:
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except Exception:
                return {}
            return data if isinstance(data, dict) else {}
        return {}

    def _file_stamp(self) -> tuple[int, int] | None:
        """文件戳：外部进程改过文件就变，用来判断内存里那份还新不新鲜。"""
        try:
            st = self.path.stat()
        except OSError:
            return None
        return st.st_mtime_ns, st.st_size

    def _refresh_locked(self) -> None:
        stamp = self._file_stamp()
        if stamp != self._stamp:
            self._data = self._load()
            self._stamp = stamp

    def get(self, key: str, default=None):
        with self._lock:
            self._refresh_locked()
            return self._data.get(key, default)

    def set(self, key: str, value) -> None:
        with self._lock:
            self._refresh_locked()      # 先吸收外部改动，别用旧内存盖掉
            self._data[key] = value
            self.save()

    def save(self) -> None:
        with self._lock:
            self._write_locked()

    def _write_locked(self) -> None:
        # 写前再读一遍盘：万一另一入口刚刚加了键（命令行 presets set、
        # 界面另开一个窗口改设置），合并进来而不是覆盖掉。
        disk = self._load()
        if isinstance(disk, dict) and disk:
            merged = dict(disk)
            merged.update(self._data)
            self._data = merged
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        tmp.replace(self.path)
        self._stamp = self._file_stamp()
