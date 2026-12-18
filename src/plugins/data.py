"""数据表格域插件：CSV / TSV / JSON / JSONL / XLSX / XLS / ODS 互转。

与其他域完全同构：策略只声明支持的格式对，差异步骤是
"规划输出路径 + 调引擎"，探测、校验、产物检查由模板方法保证。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DATA, Format, Job, Result
from domain.ports import Engine

# 源格式 → 可转目标（不列自身）
_TARGETS = {
    "csv": ["xlsx", "json", "jsonl", "tsv", "md"],
    "tsv": ["xlsx", "json", "jsonl", "csv", "md"],
    "json": ["xlsx", "csv", "tsv", "jsonl", "md"],
    "jsonl": ["xlsx", "csv", "tsv", "json", "md"],
    "xlsx": ["csv", "tsv", "json", "jsonl", "md"],
    "xls": ["xlsx", "csv", "tsv", "json", "jsonl", "md"],
    "ods": ["xlsx", "csv", "tsv", "json", "jsonl", "md"],
}


class DataConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DATA

    def supported_targets(self, src: Format) -> list[Format]:
        if src.category != DATA:
            return []
        return [Format(ext, DATA) for ext in _TARGETS.get(src.ext.lower(), [])]

    def do_convert(self, job: Job, engine: Engine, src: Format) -> Result:
        output = self.storage.plan_output(
            job.primary_source, job.target_format.ext
        )
        # 把探测到的源格式交给引擎，避免引擎再按后缀猜（.ndjson 等别名已归一）
        preset = {**job.preset, "src_ext": src.ext.lower()}
        try:
            return engine.run(job, preset, output)
        finally:
            self.storage.release_reservation(output)
