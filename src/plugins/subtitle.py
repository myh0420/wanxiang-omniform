"""字幕插件：SRT / WebVTT / ASS / TTML / SBV / SAMI / LRC 互转。"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import SUBTITLE, Format, Job, Result
from domain.ports import Engine

_TARGETS = ("srt", "vtt", "ass", "ttml", "sbv", "sami", "lrc")


class SubtitleConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return SUBTITLE

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != SUBTITLE:
            return []
        return [Format(ext, SUBTITLE) for ext in _TARGETS if ext != src.ext.lower()]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(
            job.primary_source, job.target_format.ext
        )
        try:
            # 把探测到的真实扩展名交给引擎，.ssa 已归一成 ass
            result = engine.run(
                job, {**job.preset, "src_ext": src.ext.lower()}, output
            )
            if not result.ok:
                output.unlink(missing_ok=True)
            return result
        finally:
            self.storage.release_reservation(output)
