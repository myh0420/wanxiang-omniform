"""办公文档插件：Office / OpenDocument / 文本型文档 → PDF / docx。

和 DocumentConverter 分开，避免把 docx 的 OOXML 校验、PDF→docx 逻辑
与一批“只借 LibreOffice 导 PDF”的格式混在同一个策略里。这里只声明
能力与输出路径，具体执行交给 OfficeEngine。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Job, Result
from domain.ports import Engine
from infrastructure.output_naming import output_suffix

# 这些格式都能被 LibreOffice 打开。docx 仍由 DocumentConverter
# 负责，保留它原有的 OOXML 校验与错误提示。
# 目标只开放 LibreOffice 能稳定导出的：PDF；部分文字型格式再开放 docx。
OFFICE_TARGETS = {
    "doc": ("pdf", "docx"),
    "ppt": ("pdf", "slides-png", "slides-jpg"),
    "pptx": ("pdf", "slides-png", "slides-jpg"),
    "odt": ("pdf", "docx"),
    "odp": ("pdf", "slides-png", "slides-jpg"),
    "rtf": ("pdf", "docx"),
    "txt": ("pdf", "docx"),
    "html": ("pdf", "docx"),
    "xls": ("pdf",),
    "xlsx": ("pdf",),
    "ods": ("pdf",),
}


class OfficeConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DOCUMENT

    def supported_targets(self, src: Format) -> list[Format]:
        targets = OFFICE_TARGETS.get(src.ext.lower())
        if not targets:
            return []
        return [Format(ext, DOCUMENT) for ext in targets]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        target_ext = job.target_format.ext
        if target_ext in ("slides-png", "slides-jpg"):
            output = self.storage.plan_output_dir(
                job.primary_source,
                suffix=output_suffix(job.language, "slides", "幻灯片"),
            )
        else:
            output = self.storage.plan_output(job.primary_source, target_ext)
        try:
            result = engine.run(job, job.preset, output)
            if not result.ok:
                try:
                    if output.is_dir():
                        import shutil
                        shutil.rmtree(output, ignore_errors=True)
                    elif output.is_file():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            self.storage.release_reservation(output)
