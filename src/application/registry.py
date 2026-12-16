"""注册表：按 (源格式, 目标格式) 找到正确的转换策略。

新增格式 = 注册一行，主干不动。天然支持第三方插件。
"""
from __future__ import annotations

from domain.model import Format, Job
from domain.ports import Converter


class ConverterRegistry:
    def __init__(self) -> None:
        self._converters: list[Converter] = []

    def register(self, converter: Converter) -> None:
        self._converters.append(converter)

    def converters(self) -> list[Converter]:
        """路由规划需要遍历全部转换器，复制一份避免调用方误改注册表。"""
        return list(self._converters)

    def find(self, src: Format, dst: Format) -> Converter | None:
        for c in self._converters:
            if c.supports(src, dst):
                return c
        return None

    def targets_for(self, src: Format) -> list[Format]:
        """智能过滤：返回该源格式所有可转的目标，界面只显示这些。"""
        seen: set[tuple[str, str | None]] = set()
        out: list[Format] = []
        for c in self._converters:
            for f in c.supported_targets(src):
                key = (f.ext, f.codec)
                if key not in seen:
                    seen.add(key)
                    out.append(f)
        return out
