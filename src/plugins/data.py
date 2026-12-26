"""数据表格域插件：CSV / TSV / JSON / JSONL / XLSX / XLS / ODS 互转。

与其他域完全同构：策略只声明支持的格式对，差异步骤是
"规划输出路径 + 调引擎"，探测、校验、产物检查由模板方法保证。
"""
from __future__ import annotations

from domain.converter import BaseConverter
from domain.model import DATA, Format, Job, Result
from domain.ports import Engine
from infrastructure.engines.columnar import available as columnar_available

# 源格式 → 可转目标（不列自身）
_TARGETS = {
    "csv": ["xlsx", "xls", "ods", "json", "jsonl", "tsv", "md"],
    "tsv": ["xlsx", "xls", "ods", "json", "jsonl", "csv", "md"],
    "json": ["xlsx", "xls", "ods", "csv", "tsv", "jsonl", "md"],
    "jsonl": ["xlsx", "xls", "ods", "csv", "tsv", "json", "md"],
    # xlsx → xlsx 是「重存一次」：表格进、表格出，公式原文与数字格式都保住，
    # 顺手去掉空行、补表头样式。也是数据域唯一能保住公式的组合。
    "xlsx": ["xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "md"],
    "xls": ["xlsx", "ods", "csv", "tsv", "json", "jsonl", "md"],
    "ods": ["xlsx", "xls", "csv", "tsv", "json", "jsonl", "md"],
    # dBASE / FoxPro 单表数据库：读成统一 Table 后按普通表格写出
    "dbf": ["xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "md"],
    # SQLite 单文件数据库：默认第一张表，可用 --sheet / preset["sheet"] 指定表名
    "sqlite": ["xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "md"],
    # 日历 / 名片：结构化文本 → 表格或 JSON
    "ics": ["xlsx", "xls", "ods", "csv", "json", "jsonl", "md"],
    "vcf": ["xlsx", "xls", "ods", "csv", "json", "jsonl", "md"],
}

# 所有二维表源都能写 Avro；Avro 源也能读成其他表格
for _targets in _TARGETS.values():
    if "avro" not in _targets:
        _targets.append("avro")
    if "html" not in _targets:
        _targets.append("html")
_TARGETS["avro"] = ["xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "md", "html"]

# Parquet / ORC 依赖可选 PyArrow；未安装时目标列表会隐藏，避免点了才报错
_COLUMNAR = ("parquet", "orc")
for _targets in _TARGETS.values():
    for _ext in _COLUMNAR:
        if _ext not in _targets:
            _targets.append(_ext)
for _ext in _COLUMNAR:
    _TARGETS[_ext] = ["xlsx", "xls", "ods", "csv", "tsv", "json", "jsonl", "avro", "md", "html"]

# 文档里带的表格也能直接落到表格文件：Markdown 管道表格、HTML <table>
_TABLE_DOC_SOURCES = {
    "md": ["xlsx", "xls", "ods", "avro", *_COLUMNAR],
    "html": ["xlsx", "xls", "ods", "avro", *_COLUMNAR],
}

# 二维表直出 PDF：引擎用 PyMuPDF 排版，不再绕 xlsx + LibreOffice。
# ics / vcf 是"一条一条"的清单（日历、名片），排成表格页没有意义，不给 PDF。
for _src, _target_list in list(_TARGETS.items()) + list(_TABLE_DOC_SOURCES.items()):
    if _src in ("ics", "vcf"):
        continue
    if "pdf" not in _target_list:
        _target_list.append("pdf")
_ALL_SOURCES = tuple(_TARGETS) + tuple(_TABLE_DOC_SOURCES)
_PDF_EXTS = {"pdf"}


class DataConverter(BaseConverter):
    def __init__(self, detector, engine: Engine, storage) -> None:
        super().__init__(detector, engine)
        self.storage = storage

    def target_category(self) -> str:
        return DATA

    def supported_targets(self, src: Format) -> list[Format]:
        ext = src.ext.lower()
        columnar = columnar_available()
        if ext in _COLUMNAR and not columnar:
            return []
        if ext in _TABLE_DOC_SOURCES:
            targets = [Format(target, DATA) for target in _TABLE_DOC_SOURCES[ext]]
        elif src.category != DATA:
            return []
        else:
            targets = [Format(target, DATA) for target in _TARGETS.get(ext, [])]
        if not columnar:
            targets = [t for t in targets if t.ext not in _COLUMNAR]
        return targets

    def supports(self, src: Format, dst: Format) -> bool:
        """PDF 目标按文档域登记，这里按扩展名放行。"""
        if dst.ext.lower() in _PDF_EXTS:
            ext = src.ext.lower()
            if src.category != DATA:
                return False
            declared = _TARGETS.get(ext) or _TABLE_DOC_SOURCES.get(ext) or []
            return "pdf" in declared
        return super().supports(src, dst)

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
