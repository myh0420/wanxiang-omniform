"""数据表格引擎适配器：CSV / TSV / JSON / JSONL / XLSX 互转。

思路：先把任意一种格式读成统一的 Table（表头 + 行），再按目标格式写出。
CSV/TSV/JSON 用标准库；XLSX 用 openpyxl（纯 Python，仅在 xlsx 路径按需导入）。
表头命名、类型转换、编码探测、公式注入防护都在这一层收口。
"""
from __future__ import annotations

import csv
import io
import json
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path

from domain.model import Job, Result


@dataclass
class Table:
    """统一的二维表：headers 为列名，rows 为值行（保留原始类型）。"""

    headers: list[str]
    rows: list[list[object]]


# 安全的数字形态：可选负号、无多余前导零、长度受限（避免把长编号当数字丢精度）
_NUM_RE = re.compile(r"^-?(0|[1-9]\d{0,14})(\.\d+)?$")


# --------------------------------------------------------------------------
# 通用工具
# --------------------------------------------------------------------------
def _decode(data: bytes) -> str:
    """编码探测：UTF-16 BOM → UTF-8(含 BOM) → GB18030 → Big5 → 容错兜底。"""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def _normalize(headers: list, rows: list[list]) -> Table:
    """列名去重补空、数据行按列数对齐（不足补 None，超出忽略）。"""
    counts: dict[str, int] = {}
    clean: list[str] = []
    for i, h in enumerate(headers):
        name = str(h).strip() if h not in (None, "") else ""
        name = name or f"列{i + 1}"
        if name in counts:
            counts[name] += 1
            name = f"{name}_{counts[name]}"
        else:
            counts[name] = 1
        clean.append(name)
    width = len(clean)
    out: list[list[object]] = []
    for r in rows:
        r = list(r)
        if len(r) < width:
            r.extend([None] * (width - len(r)))
        else:
            r = r[:width]
        out.append(r)
    return Table(clean, out)


def _is_blank_row(row: list) -> bool:
    return all(v is None or (isinstance(v, str) and not v.strip()) for v in row)


def _iso(value: object) -> str:
    """日期时间 → ISO 文本；零点整的 datetime 只保留日期（Excel 里日期常带 00:00:00）。"""
    if isinstance(value, datetime):
        if value.hour == 0 and value.minute == 0 and value.second == 0 \
                and value.microsecond == 0:
            return value.date().isoformat()
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


def _to_text(value: object) -> str:
    """单元格 → 文本（CSV/TSV 用）。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e16:
            return str(int(value))
        return repr(value)
    if isinstance(value, (datetime, date, time)):
        return _iso(value)
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _json_default(obj: object) -> str:
    if isinstance(obj, (datetime, date, time)):
        return _iso(obj)
    return str(obj)


def _pure(value: object) -> object:
    """JSON 输出前的轻清洗：日期时间转 ISO 字符串，其余原样保留。"""
    if isinstance(value, (datetime, date, time)):
        return _iso(value)
    return value


# --------------------------------------------------------------------------
# 读：各种格式 → Table
# --------------------------------------------------------------------------
def _sniff_delimiter(text: str) -> str:
    sample = "\n".join(text.splitlines()[:20])
    try:
        return csv.Sniffer().sniff(sample, delimiters=",;\t|").delimiter
    except csv.Error:
        return ","


def _read_delimited(text: str, delimiter: str | None) -> Table:
    if delimiter is None:
        delimiter = _sniff_delimiter(text)
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows = [r for r in reader if not _is_blank_row(r)]
    if not rows:
        raise ValueError("文件为空，没有可转换的表格内容")
    header, body = list(rows[0]), rows[1:]
    max_width = max(len(r) for r in rows)
    while len(header) < max_width:
        header.append("")
    return _normalize(header, body)


def _table_from_json(data: object) -> Table:
    if isinstance(data, dict):
        return Table(["键", "值"], [[k, v] for k, v in data.items()])
    if not isinstance(data, list):
        return Table(["值"], [[data]])
    if not data:
        raise ValueError("JSON 中没有数据")
    if all(isinstance(x, dict) for x in data):
        headers: list[str] = []
        for item in data:
            for k in item:
                if str(k) not in headers:
                    headers.append(str(k))
        rows = [[item.get(k) for k in headers] for item in data]
        return Table(headers, rows)
    if all(isinstance(x, (list, tuple)) for x in data):
        width = max(len(x) for x in data)
        headers = [f"列{i + 1}" for i in range(width)]
        return _normalize(headers, [list(x) for x in data])
    return Table(["值"], [[x] for x in data])


def _read_json(text: str) -> Table:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"JSON 解析失败（第 {exc.lineno} 行）：{exc.msg}") from exc
    return _table_from_json(data)


def _read_jsonl(text: str) -> Table:
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("JSONL 文件为空，没有可转换的表格内容")
    items: list[object] = []
    for i, line in enumerate(lines, 1):
        try:
            items.append(json.loads(line))
        except json.JSONDecodeError as exc:
            raise ValueError(f"JSONL 第 {i} 行解析失败：{exc.msg}") from exc
    return _table_from_json(items)


def _read_xlsx(path: Path, preset: dict) -> Table:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的提示
        raise RuntimeError("未安装 openpyxl，无法处理 xlsx（请先运行 安装依赖）") from exc

    wb = load_workbook(filename=str(path), read_only=True, data_only=True)
    try:
        sheet = preset.get("sheet")
        if sheet:
            if sheet not in wb.sheetnames:
                raise ValueError(
                    f"工作表「{sheet}」不存在，可选：{'、'.join(wb.sheetnames)}"
                )
            ws = wb[sheet]
        else:
            ws = wb.active or wb.worksheets[0]
        raw = [list(r) for r in ws.iter_rows(values_only=True)
               if not _is_blank_row(r)]
    finally:
        wb.close()

    if not raw:
        raise ValueError("工作表为空，没有可转换的表格内容")
    header = ["" if v is None else v for v in raw[0]]
    max_width = max(len(r) for r in raw)
    while len(header) < max_width:
        header.append("")
    return _normalize(header, raw[1:])


# --------------------------------------------------------------------------
# 写：Table → 各种格式
# --------------------------------------------------------------------------
def _guard_formula(text: str) -> str:
    """CSV/TSV 防公式注入：危险前缀前置单引号。

    = + @ 制表符 回车 一律视为可疑；"-" 只在不是合法数字时处理，
    避免把 -5 这类负数写成文本。
    """
    if not text:
        return text
    first = text[0]
    if first in "=+@\t\r":
        return "'" + text
    if first == "-" and not _NUM_RE.match(text.strip()):
        return "'" + text
    return text


def _write_delimited(table: Table, output: Path, delimiter: str,
                     job: Job) -> None:
    # utf-8-sig：Windows Excel 直接双击打开中文不乱码
    with open(output, "w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, delimiter=delimiter, lineterminator="\n")
        writer.writerow([_guard_formula(h) for h in table.headers])
        total = max(len(table.rows), 1)
        for i, row in enumerate(table.rows, 1):
            writer.writerow([_guard_formula(_to_text(v)) for v in row])
            if i % 2000 == 0:
                job.progress = round(40 + 60 * i / total, 1)


def _write_json(table: Table, output: Path, lines: bool) -> None:
    records = [
        {h: _pure(_coerce_number(v)) for h, v in zip(table.headers, row, strict=False)}
        for row in table.rows
    ]
    with open(output, "w", encoding="utf-8", newline="\n") as f:
        if lines:
            for rec in records:
                f.write(json.dumps(rec, ensure_ascii=False,
                                   default=_json_default) + "\n")
        else:
            json.dump(records, f, ensure_ascii=False, indent=2,
                      default=_json_default)
            f.write("\n")


def _write_markdown(table: Table, output: Path) -> None:
    """把表写成 Markdown 管道表格：转义竖线、单元格换行转 <br>。"""
    def cell(value: object) -> str:
        text = _to_text(value)
        return (text.replace("|", "\\|")
                    .replace("\r\n", "<br>")
                    .replace("\n", "<br>")
                    .replace("\r", "<br>"))

    lines = [
        "| " + " | ".join(cell(h) for h in table.headers) + " |",
        "| " + " | ".join("---" for _ in table.headers) + " |",
    ]
    for row in table.rows:
        lines.append("| " + " | ".join(cell(v) for v in row) + " |")
    output.write_text("\n".join(lines) + "\n", encoding="utf-8")


def _coerce_number(value: object) -> object:
    """安全的数字形态文本转数字；带前导零的编号（如 0012）保持文本。"""
    if isinstance(value, str):
        s = value.strip()
        if s and _NUM_RE.match(s):
            return int(s) if "." not in s else float(s)
    return value


def _disp_width(text: str) -> int:
    return sum(2 if ord(c) > 127 else 1 for c in text)


def _write_xlsx(table: Table, output: Path, job: Job) -> None:
    try:
        from openpyxl import Workbook
        from openpyxl.styles import Alignment, Font, PatternFill
        from openpyxl.utils import get_column_letter
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 openpyxl，无法写出 xlsx（请先运行 安装依赖）") from exc

    wb = Workbook()
    ws = wb.active
    ws.title = "数据"

    header_font = Font(bold=True, color="FFFFFF")
    header_fill = PatternFill("solid", fgColor="0F6E56")   # 与界面主色一致

    widths = [max(_disp_width(h), 8) for h in table.headers]
    for col, h in enumerate(table.headers, 1):
        cell = ws.cell(row=1, column=col, value=h)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = Alignment(vertical="center")
    ws.freeze_panes = "A2"

    total = max(len(table.rows), 1)
    for r, row in enumerate(table.rows, 2):
        for c, raw in enumerate(row, 1):
            value = _coerce_number(raw)
            if isinstance(value, (datetime, date, time)):
                value = _iso(value)
            elif isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            cell = ws.cell(row=r, column=c, value=value)
            # 防公式注入：危险前缀的文本一律按字符串写入，不交给 Excel 求值
            if isinstance(value, str) and _guard_formula(value) != value:
                cell.data_type = "s"
            if r <= 1000 and c <= len(widths):
                widths[c - 1] = max(widths[c - 1], _disp_width(_to_text(value)))
        if r % 2000 == 0:
            job.progress = round(40 + 50 * r / total, 1)

    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(w + 2, 50)
    if table.headers:
        last_col = get_column_letter(len(table.headers))
        ws.auto_filter.ref = f"A1:{last_col}{len(table.rows) + 1}"

    wb.save(output)
    wb.close()


# --------------------------------------------------------------------------
# 引擎适配器
# --------------------------------------------------------------------------
class DataEngine:
    """表格引擎：领域层不知道背后是标准库还是 openpyxl。"""

    def available(self) -> bool:
        # CSV/TSV/JSON 只用标准库；xlsx 路径在用到时才检查 openpyxl 并给出提示
        return True

    def run(self, job: Job, preset: dict, output) -> Result:
        src_ext = str(
            preset.get("src_ext") or job.primary_source.suffix.lstrip(".")
        ).lower()
        target_ext = job.target_format.ext.lower()
        try:
            table = self._read(job, src_ext, preset)
            job.progress = 40.0
            self._write(table, Path(output), target_ext, job)
        except Exception as exc:
            return Result.failure(f"表格转换出错：{exc}")
        return Result.success(Path(output))

    # ---- 读 ----
    def _read(self, job: Job, src_ext: str, preset: dict) -> Table:
        path = job.primary_source
        if src_ext == "xlsx":
            return _read_xlsx(path, preset)
        text = _decode(path.read_bytes())
        if src_ext == "csv":
            return _read_delimited(text, None)
        if src_ext == "tsv":
            return _read_delimited(text, "\t")
        if src_ext == "json":
            return _read_json(text)
        if src_ext in ("jsonl", "ndjson"):
            return _read_jsonl(text)
        raise ValueError(f"不支持读取 .{src_ext} 文件")

    # ---- 写 ----
    def _write(self, table: Table, output: Path, target_ext: str,
               job: Job) -> None:
        if target_ext == "csv":
            _write_delimited(table, output, ",", job)
        elif target_ext == "tsv":
            _write_delimited(table, output, "\t", job)
        elif target_ext in ("json", "jsonl"):
            _write_json(table, output, lines=(target_ext == "jsonl"))
        elif target_ext == "xlsx":
            _write_xlsx(table, output, job)
        elif target_ext == "md":
            _write_markdown(table, output)
        else:
            raise ValueError(f"不支持写出 .{target_ext} 文件")
