"""数据表格引擎适配器：CSV / TSV / JSON / JSONL / XLSX / XLS / ODS 互转。

思路：先把任意一种格式读成统一的 Table（表头 + 行），再按目标格式写出。
CSV/TSV/JSON/ODS 用标准库；XLSX 用 openpyxl、XLS 用 xlrd（仅对应路径按需导入）。
表头命名、类型转换、编码探测、公式注入防护都在这一层收口。
"""
from __future__ import annotations

import csv
import io
import json
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time
from html.parser import HTMLParser
from pathlib import Path

from domain.model import Job, Result
from infrastructure.textio import decode_text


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


def _trim_trailing_blank(row: list[object]) -> list[object]:
    """去掉行尾的空单元格：ODS/XLS 常把整行按工作表最大列数重复填充。"""
    end = len(row)
    while end and (row[end - 1] is None
                   or (isinstance(row[end - 1], str)
                       and not row[end - 1].strip())):
        end -= 1
    return row[:end]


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


class _TableHTMLParser(HTMLParser):
    """只抽第一张表：单元格文本、colspan 展开，忽略表格内的嵌套结构。"""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.done = False
        self.rows: list[list[str]] = []
        self.row: list[str] | None = None
        self.cell: list[str] | None = None
        self.colspan = 1

    def handle_starttag(self, tag: str, attrs) -> None:
        if self.done:
            return
        tag = tag.lower()
        if tag == "table":
            self.depth += 1
            return
        if self.depth != 1:
            return
        if tag == "tr":
            self.row = []
        elif tag in ("td", "th") and self.row is not None:
            self.cell = []
            try:
                self.colspan = max(1, int(dict(attrs).get("colspan") or 1))
            except (TypeError, ValueError):
                self.colspan = 1
        elif tag == "br" and self.cell is not None:
            self.cell.append("\n")

    def handle_data(self, data: str) -> None:
        if self.cell is not None and not self.done:
            self.cell.append(data)

    def handle_endtag(self, tag: str) -> None:
        if self.done:
            return
        tag = tag.lower()
        if tag == "table":
            self.depth -= 1
            if self.depth == 0:
                self.done = True
            return
        if self.depth != 1:
            return
        if tag in ("td", "th") and self.cell is not None:
            text = "".join(self.cell).strip()
            if self.row is not None:
                self.row.append(text)
                self.row.extend([""] * (self.colspan - 1))
            self.cell = None
            self.colspan = 1
        elif tag == "tr" and self.row is not None:
            if any(v.strip() for v in self.row):
                self.rows.append(self.row)
            self.row = None


def _read_html_table(text: str) -> Table:
    parser = _TableHTMLParser()
    parser.feed(text)
    parser.close()
    if not parser.rows:
        raise ValueError("HTML 中没有找到可转换的表格（<table>）")
    width = max(len(r) for r in parser.rows)
    rows = [r + [""] * (width - len(r)) for r in parser.rows]
    header = rows[0]
    body = [[_coerce_cell(v) for v in r] for r in rows[1:]]
    if not body:
        raise ValueError("HTML 表格只有表头，没有数据行")
    return _normalize(header, body)


def _coerce_cell(value: str) -> object:
    """HTML/Markdown 单元格是文本；只有安全数字形态才转数字。"""
    s = value.strip()
    if s and _NUM_RE.match(s):
        return int(s) if "." not in s else float(s)
    return value


def _read_markdown_table(text: str) -> Table:
    try:
        import markdown
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 markdown，无法读取 Markdown 表格") from exc
    html = markdown.markdown(text, extensions=["tables"])
    return _read_html_table(html)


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
        raw = [_trim_trailing_blank(r) for r in raw]
    finally:
        wb.close()

    if not raw:
        raise ValueError("工作表为空，没有可转换的表格内容")
    header = ["" if v is None else v for v in raw[0]]
    max_width = max(len(r) for r in raw)
    while len(header) < max_width:
        header.append("")
    return _normalize(header, raw[1:])


def _read_xls(path: Path, preset: dict) -> Table:
    """旧版 Excel（BIFF .xls）：用 xlrd 读缓存值，公式不求值。"""
    try:
        import xlrd
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的提示
        raise RuntimeError(
            "未安装 xlrd，无法处理 xls（请先运行 安装依赖）"
        ) from exc

    try:
        wb = xlrd.open_workbook(filename=str(path), on_demand=True)
    except Exception as exc:
        raise ValueError(
            "无法读取 .xls：文件可能已损坏、被加密，或并不是真正的 Excel 97-2003 文件。"
        ) from exc

    try:
        sheet_name = preset.get("sheet")
        if sheet_name:
            if sheet_name not in wb.sheet_names():
                raise ValueError(
                    f"工作表「{sheet_name}」不存在，可选：{'、'.join(wb.sheet_names())}"
                )
            ws = wb.sheet_by_name(sheet_name)
        else:
            if wb.nsheets == 0:
                raise ValueError("工作簿里没有工作表")
            ws = wb.sheet_by_index(0)

        raw: list[list[object]] = []
        for r in range(ws.nrows):
            row: list[object] = []
            for c in range(ws.ncols):
                cell = ws.cell(r, c)
                row.append(_xls_cell(cell, wb.datemode))
            row = _trim_trailing_blank(row)
            if not _is_blank_row(row):
                raw.append(row)
    finally:
        wb.release_resources()

    if not raw:
        raise ValueError("工作表为空，没有可转换的表格内容")
    header = ["" if v is None else v for v in raw[0]]
    max_width = max(len(r) for r in raw)
    while len(header) < max_width:
        header.append("")
    return _normalize(header, raw[1:])


def _xls_cell(cell, datemode: int) -> object:
    """xlrd 单元格 → Python 值；日期/时间按 Excel 序列值还原。"""
    import xlrd

    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return None
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return bool(cell.value)
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            parts = xlrd.xldate_as_tuple(cell.value, datemode)
        except Exception:
            return cell.value
        year, month, day, hour, minute, second = parts
        if (year, month, day) == (0, 0, 0):
            return time(hour, minute, second)
        if (hour, minute, second) == (0, 0, 0):
            return date(year, month, day)
        return datetime(year, month, day, hour, minute, second)
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#ERR")
    value = cell.value
    if isinstance(value, float) and value.is_integer() and abs(value) < 1e16:
        return int(value)
    return value


# ODS 的 XML 命名空间
_ODS_TABLE = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
_ODS_OFFICE = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
_ODS_TEXT = "urn:oasis:names:tc:opendocument:xmlns:text:1.0"


def _ods_tag(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _ods_inline(el: ET.Element) -> str:
    """拼接 ODF 文本：text:s / tab / line-break 这些空元素必须显式还原。"""
    out = [el.text or ""]
    for child in el:
        tag = child.tag
        if tag == _ods_tag(_ODS_TEXT, "s"):
            try:
                count = max(1, int(child.get(_ods_tag(_ODS_TEXT, "c"), "1")))
            except ValueError:
                count = 1
            out.append(" " * count)
        elif tag == _ods_tag(_ODS_TEXT, "tab"):
            out.append("\t")
        elif tag == _ods_tag(_ODS_TEXT, "line-break"):
            out.append("\n")
        else:
            out.append(_ods_inline(child))
        out.append(child.tail or "")
    return "".join(out)


def _ods_cell_text(cell: ET.Element) -> str:
    return "\n".join(
        _ods_inline(p) for p in cell.findall(_ods_tag(_ODS_TEXT, "p"))
    )


def _ods_value(cell: ET.Element) -> object:
    """读取 ODS 单元格的缓存值；公式单元格也优先用 office:value。"""
    kind = cell.get(_ods_tag(_ODS_OFFICE, "value-type"))
    raw = cell.get(_ods_tag(_ODS_OFFICE, "value"))
    if kind in ("float", "percentage", "currency") and raw is not None:
        try:
            num = float(raw)
            if num.is_integer() and abs(num) < 1e16:
                return int(num)
            return num
        except ValueError:
            return raw
    if kind == "boolean":
        return (cell.get(_ods_tag(_ODS_OFFICE, "boolean-value"), "")
                .lower() == "true")
    if kind == "date":
        raw = cell.get(_ods_tag(_ODS_OFFICE, "date-value")) or ""
        try:
            if "T" in raw:
                return datetime.fromisoformat(raw)
            if raw:
                return date.fromisoformat(raw)
        except ValueError:
            pass
        return raw
    if kind == "time":
        # ODF 时间是 ISO 8601 duration（PT12H30M）；表格里保持文本更稳
        return cell.get(_ods_tag(_ODS_OFFICE, "time-value")) or _ods_cell_text(cell)
    if kind == "string":
        return cell.get(_ods_tag(_ODS_OFFICE, "string-value")) or _ods_cell_text(cell)
    text = _ods_cell_text(cell)
    return text if text != "" else None


def _read_ods(path: Path, preset: dict) -> Table:
    """ODS：直接解析 content.xml，不依赖 LibreOffice / odfpy。

    只展开普通单元格和覆盖单元格；合并单元格的覆盖区域按空值处理，
    与 xlsx 读取时“左上角有值、其余为空”的行为一致。
    """
    try:
        with zipfile.ZipFile(path) as zf:
            info = zf.getinfo("content.xml")
            # content.xml 是纯文本；超过 200MB 基本可判定为异常/压缩炸弹
            if info.file_size > 200 * 1024 * 1024:
                raise ValueError("ODS 的 content.xml 过大，已中止解析")
            data = zf.read(info)
    except KeyError as exc:
        raise ValueError("无法读取 .ods：缺少 content.xml") from exc
    except (zipfile.BadZipFile, OSError) as exc:
        raise ValueError("无法读取 .ods：文件不是有效的 OpenDocument 表格") from exc

    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError(f"ODS 内容解析失败：{exc}") from exc

    tables = root.findall(f".//{_ods_tag(_ODS_TABLE, 'table')}")
    if not tables:
        raise ValueError("ODS 中没有工作表")

    sheet_name = preset.get("sheet")
    if sheet_name:
        table = next(
            (t for t in tables
             if t.get(_ods_tag(_ODS_TABLE, "name")) == sheet_name),
            None,
        )
        if table is None:
            names = [t.get(_ods_tag(_ODS_TABLE, "name"), "") for t in tables]
            raise ValueError(
                f"工作表「{sheet_name}」不存在，可选：{'、'.join(names)}"
            )
    else:
        table = tables[0]

    raw: list[list[object]] = []
    max_rows = 200_000
    for row in table.iter(_ods_tag(_ODS_TABLE, "table-row")):
        try:
            row_repeat = max(1, int(row.get(
                _ods_tag(_ODS_TABLE, "number-rows-repeated"), "1")))
        except ValueError:
            row_repeat = 1
        values: list[object] = []
        for cell in row:
            tag = cell.tag
            if tag == _ods_tag(_ODS_TABLE, "covered-table-cell"):
                try:
                    repeat = max(1, int(cell.get(
                        _ods_tag(_ODS_TABLE, "number-columns-repeated"), "1")))
                except ValueError:
                    repeat = 1
                values.extend([None] * min(repeat, 16_384 - len(values)))
                continue
            if tag != _ods_tag(_ODS_TABLE, "table-cell"):
                continue
            try:
                repeat = max(1, int(cell.get(
                    _ods_tag(_ODS_TABLE, "number-columns-repeated"), "1")))
            except ValueError:
                repeat = 1
            value = _ods_value(cell)
            # 防止畸形文件用超大的重复列数把内存打满
            values.extend([value] * min(repeat, 16_384 - len(values)))
        values = _trim_trailing_blank(values)
        if not values or _is_blank_row(values):
            continue
        # 空行不保留；重复行只在确实有内容时展开
        for _ in range(min(row_repeat, max_rows - len(raw))):
            raw.append(list(values))
        if len(raw) >= max_rows:
            raise ValueError(f"工作表行数超过上限（{max_rows} 行）")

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
        if src_ext == "xls":
            return _read_xls(path, preset)
        if src_ext == "ods":
            return _read_ods(path, preset)
        text = decode_text(path.read_bytes())
        if src_ext == "csv":
            return _read_delimited(text, None)
        if src_ext == "tsv":
            return _read_delimited(text, "\t")
        if src_ext == "json":
            return _read_json(text)
        if src_ext in ("jsonl", "ndjson"):
            return _read_jsonl(text)
        if src_ext == "md":
            return _read_markdown_table(text)
        if src_ext == "html":
            return _read_html_table(text)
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
