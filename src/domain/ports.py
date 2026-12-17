"""端口协议（依赖倒置的关键）。

领域层定义"需要什么能力"，基础设施层去实现。
领域层不知道 Pillow、FFmpeg 的存在。
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Protocol

if TYPE_CHECKING:
    from .model import Format, Job, Result


class Detector(Protocol):
    """探测文件真实格式（不信任扩展名）。"""

    def detect(self, path) -> Format: ...


class Engine(Protocol):
    """外部引擎适配器：把具体工具统一成 run(job, preset, output)。

    output 由基础设施层的存储规划好传入，领域层不碰落盘路径。
    """

    def available(self) -> bool:
        """引擎是否就绪（缺失时界面引导下载）。"""
        ...

    def run(self, job: Job, preset: dict, output) -> Result: ...


class Converter(Protocol):
    """格式转换策略：声明支持的格式对并执行转换。"""

    def target_category(self) -> str: ...

    def supported_targets(self, src: Format) -> list[Format]: ...

    def supports(self, src: Format, dst: Format) -> bool: ...

    def convert(self, job: Job, engine: Engine | None = None) -> Result: ...


class ProgressSink(Protocol):
    """观察者：进度/完成/失败事件的接收方。"""

    def on_progress(self, job: Job, percent: float) -> None: ...

    def on_done(self, job: Job, result: Result) -> None: ...

    def on_failed(self, job: Job, error: str) -> None: ...
