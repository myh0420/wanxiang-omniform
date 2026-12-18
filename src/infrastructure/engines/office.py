"""Office/OpenDocument 引擎：统一把办公文档导出为 PDF / docx。

复用 DocumentEngine 的 LibreOffice 无头转换与跨进程锁，不再复制一份
临时目录、用户配置隔离和超时处理。支持格式由 OfficeConverter 声明，
这里负责执行目标格式的导出。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import Job, Result

from .document import DocumentEngine


class OfficeEngine:
    """办公文档 → PDF / docx 的引擎适配器。"""

    def __init__(self) -> None:
        self._document = DocumentEngine()

    def available(self) -> bool:
        # 由 run() 给出“未找到 LibreOffice”的具体原因；这里返回 False 会被
        # BaseConverter 统一改写成“转换引擎未就绪”，用户反而不知道该装什么。
        return True

    def run(self, job: Job, preset: dict, output: object) -> Result:
        target = job.target_format.ext.lower()
        if target == "slides-png":
            return self._document.convert_office_to_images(
                job, Path(job.primary_source), Path(output), "png"
            )
        if target == "slides-jpg":
            return self._document.convert_office_to_images(
                job, Path(job.primary_source), Path(output), "jpg"
            )
        if target not in ("pdf", "docx"):
            return Result.failure(f"Office 引擎暂不支持输出为 {target}")
        return self._document.convert_office_to(
            job, Path(job.primary_source), Path(output), target
        )
