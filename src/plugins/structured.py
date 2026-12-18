"""结构化配置插件：XML / YAML / TOML / INI / properties ↔ JSON。

只声明“源格式 → 目标格式”的能力边，具体对象模型与序列化交给
StructuredEngine。JSON 仍由 DataConverter 负责表格类目标（CSV/XLSX 等），
这里只负责配置文件类目标，两者按目标格式并存，不互相覆盖。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DATA, Format, Job, Result
from domain.ports import Engine

_CONFIG_EXTS = ("xml", "yaml", "yml", "toml", "ini", "cfg", "properties")
# 输出只列规范名，避免 yaml/yml、ini/cfg 在目标下拉里重复出现
_CONFIG_TARGETS = ("yaml", "toml", "ini", "properties", "xml")


class StructuredConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DATA

    def supported_targets(self, src: Format) -> list[Format]:
        ext = src.ext.lower()
        if ext == "json":
            return [Format(target, DATA) for target in _CONFIG_TARGETS]
        if ext in _CONFIG_EXTS:
            return [Format("json", DATA)]
        return []

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(
            job.primary_source, job.target_format.ext
        )
        preset = {**job.preset, "src_ext": src.ext.lower()}
        try:
            return engine.run(job, preset, output)
        finally:
            self.storage.release_reservation(output)
