"""事件总线：观察者模式。

内核只管发事件，Web/桌面/CLI 各自订阅，互不知晓。
新入口接入不需要改内核一行代码。
"""
from __future__ import annotations

from collections import defaultdict
from threading import Lock
from typing import Callable

from domain.model import Job, Result


class EventBus:
    """轻量同步事件总线（线程安全）。"""

    def __init__(self) -> None:
        self._subs: dict[str, list[Callable]] = defaultdict(list)
        self._lock = Lock()

    def subscribe(self, event: str, handler: Callable) -> None:
        with self._lock:
            self._subs[event].append(handler)

    def unsubscribe(self, event: str, handler: Callable) -> None:
        with self._lock:
            if handler in self._subs[event]:
                self._subs[event].remove(handler)

    def emit(self, event: str, **payload) -> None:
        with self._lock:
            handlers = list(self._subs.get(event, []))
        for h in handlers:
            try:
                h(**payload)
            except Exception as exc:
                # 单个订阅者出错不影响其他订阅者与内核，但必须可见
                import sys
                print(f"[EventBus] 订阅者处理 {event} 出错：{exc}", file=sys.stderr, flush=True)


class Events:
    PROGRESS = "job.progress"
    DONE = "job.done"
    FAILED = "job.failed"
    QUEUED = "job.queued"
    RETRY = "job.retry"
