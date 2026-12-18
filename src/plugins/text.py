"""文本/Markdown/HTML 插件：md / html / txt 之间的轻量互转。"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Job, Result
from domain.ports import Engine

_TARGETS = {
    "md": ["html", "txt"],
    "markdown": ["html", "txt"],
    "html": ["md", "txt"],
    "htm": ["md", "txt"],
    "txt": ["md"],
}


class TextConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != DOCUMENT:
            return []
        return [Format(ext, DOCUMENT) for ext in _TARGETS.get(src.ext.lower(), [])]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(job.primary_source, job.target_format.ext)
        try:
            result = engine.run(
                job, {**job.preset, "src_ext": src.ext.lower()}, output
            )
            if not result.ok:
                output.unlink(missing_ok=True)
            return result
        finally:
            self.storage.release_reservation(output)
