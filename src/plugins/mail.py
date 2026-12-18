"""邮件域插件：EML / MSG → HTML / TXT / PDF。"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Job, Result
from domain.ports import Engine


class MailConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != DOCUMENT or src.ext.lower() not in ("eml", "msg"):
            return []
        return [Format("html", DOCUMENT), Format("txt", DOCUMENT),
                Format("pdf", DOCUMENT)]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(job.primary_source, job.target_format.ext)
        try:
            return engine.run(job, job.preset, output)
        finally:
            self.storage.release_reservation(output)
