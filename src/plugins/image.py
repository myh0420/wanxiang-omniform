"""图片域插件：JPG/PNG/WebP/GIF/TIFF/BMP 互转。

策略：声明支持的格式对；差异步骤只做"调引擎 + 规划输出"。
jpg / jpeg 是同一格式的两种扩展名，比较格式对时按别名归一，避免
"jpg → jpeg 不支持"这种自相矛盾的结果。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DOCUMENT, Format, Formats, IMAGE, Job, Result
from domain.ports import Engine

# 同一格式的别名：目标扩展名按主名比较
_ALIASES = {"jpeg": "jpg", "heif": "heic"}


def _canon(ext: str) -> str:
    ext = ext.lower()
    return _ALIASES.get(ext, ext)


class ImageConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return IMAGE

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != IMAGE:
            return []
        image_formats = [Formats.PNG, Formats.JPG, Formats.WEBP,
                         Formats.GIF, Formats.TIFF, Formats.BMP,
                         Formats.HEIC, Formats.AVIF,
                         Format("ico", IMAGE)]   # 网站图标：多尺寸单文件
        targets = [f for f in image_formats if _canon(f.ext) != _canon(src.ext)]
        # 多张图片可合成一个多页 PDF（单张也成立，产物是单页 PDF）
        targets.append(Format("pdf", DOCUMENT))
        return targets

    def supports(self, src: Format, dst: Format) -> bool:
        if src.category != IMAGE:
            return False
        if dst.ext.lower() == "pdf" and dst.category == DOCUMENT:
            return True
        if dst.category != IMAGE:
            return False
        same_format = _canon(dst.ext) == _canon(src.ext)
        if same_format and dst.ext.lower() == src.ext.lower():
            return False   # 真正的同格式同扩展名，没有意义
        if same_format:
            return True    # jpg → jpeg 这类换扩展名，产物仍是同一格式，允许
        return any(_canon(f.ext) == _canon(dst.ext)
                   for f in self.supported_targets(src))

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        # 基础设施职责：规划输出路径（命名冲突处理）
        output = self.storage.plan_output(
            job.primary_source, job.target_format.ext
        )
        # 引擎适配器执行；图片引擎不涉及进度回调，进度由队列兜底
        return engine.run(job, job.preset, output)
