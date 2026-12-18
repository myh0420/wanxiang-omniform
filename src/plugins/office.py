"""办公文档插件：Office / OpenDocument / 文本型文档 → PDF。

和 DocumentConverter 分开，避免把 docx 的 OOXML 校验、PDF→docx 逻辑
与一批“只借 LibreOffice 导 PDF”的格式混在同一个策略里。这里只声明
能力与输出路径，具体执行交给 OfficeEngine。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Job, Result
from domain.ports import Engine

# 这些格式都能被 LibreOffice 打开并导出 PDF。docx 仍由 DocumentConverter
# 负责，保留它原有的 OOXML 校验与错误提示。
OFFICE_SOURCES = {
    "doc", "ppt", "pptx", "odt", "odp", "rtf", "txt", "html",
    "xls", "xlsx", "ods",
}


class OfficeConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.ext.lower() not in OFFICE_SOURCES:
            return []
        return [Format("pdf", DOCUMENT)]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(job.primary_source, "pdf")
        try:
            result = engine.run(job, job.preset, output)
            if not result.ok:
                try:
                    if output.is_file():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            self.storage.release_reservation(output)
