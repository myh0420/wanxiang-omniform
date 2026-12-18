"""SVG 引擎：借助 LibreOffice Draw 导出 PNG / PDF。

没有引入 CairoSVG：Windows 下 Cairo 运行库经常缺失，而项目本来就允许
携带 LibreOffice 便携版；复用同一套无头导出与跨进程锁，行为更可控。
"""
from __future__ import annotations

from pathlib import Path

from domain.model import Job, Result

from .document import DocumentEngine


class SvgEngine:
    def __init__(self) -> None:
        self._document = DocumentEngine()

    def available(self) -> bool:
        return True

    def run(self, job: Job, preset: dict, output: Path) -> Result:
        src = job.primary_source
        target = job.target_format.ext.lower()
        if target == "png":
            return self._document.convert_svg_to_png(job, src, output)
        if target == "pdf":
            return self._document.convert_svg_to_pdf(job, src, output)
        return Result.failure(f"不支持的 SVG 目标格式：{target}")
