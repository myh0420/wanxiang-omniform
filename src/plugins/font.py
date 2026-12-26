"""字体域插件：TTF / OTF / WOFF / WOFF2 互转（同一份轮廓换容器）。"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import FONT, Format, Formats, Job, Result
from domain.ports import Engine


class FontConverter(BaseConverter):
    def __init__(self, detector, engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return FONT

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != FONT:
            return []
        # 轮廓类型要读文件才知道，这里把四个容器都放出来：
        # 真到转换时按轮廓判定，跨轮廓给的是「为什么不行 + 下一步怎么做」。
        # woff/woff2 里可能是 glyf 也可能是 CFF，不能按扩展名提前砍目标。
        return [Formats.TTF, Formats.OTF, Formats.WOFF, Formats.WOFF2]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(job.primary_source,
                                          job.target_format.ext)
        try:
            result = engine.run(job, job.preset, output)
            if not result.ok:
                # 失败不残留半成品字体
                try:
                    if output.is_file():
                        output.unlink()
                except OSError:
                    pass
            return result
        finally:
            self.storage.release_reservation(output)
