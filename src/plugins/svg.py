"""SVG 插件：SVG → PNG / PDF。"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, IMAGE, Format, Job, Result
from domain.ports import Engine


class SvgConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return IMAGE

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != IMAGE or src.ext.lower() != "svg":
            return []
        return [Format("png", IMAGE), Format("pdf", DOCUMENT)]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(
            job.primary_source, job.target_format.ext
        )
        try:
            return engine.run(job, job.preset, output)
        finally:
            self.storage.release_reservation(output)
