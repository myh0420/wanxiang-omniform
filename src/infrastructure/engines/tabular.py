"""数据表格引擎适配器：CSV / TSV / JSON / JSONL / XLSX / XLS / ODS 互转。

思路：先把任意一种格式读成统一的 Table（表头 + 行），再按目标格式写出。
CSV/TSV/JSON/ODS 用标准库；XLSX 用 openpyxl、XLS 用 xlrd（仅对应路径按需导入）。
表头命名、类型转换、编码探测、公式注入防护都在这一层收口。
"""
from __future__ import annotations

import csv
import html
import io
import json
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import Decimal
from html.parser import HTMLParser
from pathlib import Path
from xml.sax.saxutils import escape

from domain.model import Job, Result
from infrastructure.textio import decode_text

from .avro import read_avro, write_avro


@dataclass
class Table:
    """统一的二维表：headers 为列名，rows 为值行（保留原始类型）。

    `formulas` / `formats` 是可选的"旁路信息"，与 rows 同形：
    - `formulas[r][c]`：该格的公式原文（如 `=SUM(A1:A3)`），None 表示不是公式；
    - `formats[r][c]`：该格的数字格式串（如 `0.00%`、`yyyy-mm-dd`），None 表示常规。
    只有 xlsx 源会填这两项。纯数据格式（CSV/JSON/MD/HTML/PDF）只输出 `rows`
    里的值，公式格放的是 Excel 缓存的结算结果；同族表格格式（xlsx/xls）才把
    公式与格式一起带走。读不到缓存值的公式格在 rows 里是 None，不会伪造成 0。
    """

    headers: list[str]
    rows: list[list[object]]
    formulas: list[list[str | None]] | None = None
    formats: list[list[str | None]] | None = None
    merges: list[tuple[int, int, int, int]] | None = None
    """合并单元格，坐标是 rows 内部的下标：`(r1, c1, r2, c2)`，含端点。

    xlsx 源会把 `<mergeCell ref="A2:B3">` 收进来（表头不参与，跨表头行的合并被夹到
    第一行数据）。只有能表达"合并"的目标才用得上它——xlsx 与 xls 会按坐标重新合并，
    CSV/JSON/Markdown/PDF 这些没有合并概念，值本来就在左上角那格，照常输出。
    """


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


def _align_side(rows: list[list], height: int, width: int) -> list[list]:
    """把旁路信息（公式 / 数字格式）对齐到 rows×cols：短行补 None，多列截掉。"""
    out: list[list] = []
    for r in range(height):
        row = list(rows[r]) if r < len(rows) else []
        if len(row) < width:
            row = row + [None] * (width - len(row))
        out.append(row[:width])
    return out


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


# --------------------------------------------------------------------------
# 读：ICS 日历 / VCF 名片（RFC 5545 / RFC 6350）
# --------------------------------------------------------------------------
def _unfold_pim(text: str) -> list[str]:
    """展开 iCalendar/vCard 的折行：CRLF 后以空格或制表符开头的行接回上一行。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    lines: list[str] = []
    for line in text.split("\n"):
        if line[:1] in (" ", "\t") and lines:
            lines[-1] += line[1:]
        else:
            lines.append(line)
    return lines


def _unescape_pim(value: str) -> str:
    """处理 RFC 里的 \\n、\\,、\\;、\\\\ 转义。"""
    def repl(match: re.Match[str]) -> str:
        char = match.group(1)
        return "\n" if char in ("n", "N") else char

    return re.sub(r"\\([\\,;nN])", repl, value)


def _split_pim_params(raw: str) -> dict[str, str]:
    """解析属性参数；引号内的分号不当作分隔符。"""
    params: dict[str, str] = {}
    if not raw:
        return params
    parts: list[str] = []
    buf: list[str] = []
    quoted = False
    for ch in raw:
        if ch == '"':
            quoted = not quoted
            buf.append(ch)
        elif ch == ";" and not quoted:
            parts.append("".join(buf))
            buf.clear()
        else:
            buf.append(ch)
    if buf:
        parts.append("".join(buf))
    for part in parts:
        if "=" in part:
            key, value = part.split("=", 1)
            params[key.strip().upper()] = value.strip().strip('"')
    return params


def _pim_components(text: str) -> list[dict]:
    """按 BEGIN/END 栈抽组件；嵌套的 VALARM 不会污染外层 VEVENT。"""
    components: list[dict] = []
    stack: list[dict] = []
    for line in _unfold_pim(text):
        if not line.strip():
            continue
        upper = line.upper()
        if upper.startswith("BEGIN:"):
            stack.append({"type": line[6:].strip().upper(), "props": {}})
            continue
        if upper.startswith("END:"):
            if not stack:
                continue
            comp = stack.pop()
            if comp["type"] in ("VEVENT", "VTODO", "VJOURNAL",
                                "VFREEBUSY", "VCARD"):
                components.append(comp)
            continue
        if not stack:
            continue
        match = re.match(r"^([^:;]+)(;[^:]*)?:(.*)$", line)
        if not match:
            continue
        key = match.group(1).strip().upper()
        params = _split_pim_params((match.group(2) or "").lstrip(";"))
        value = _unescape_pim(match.group(3))
        stack[-1]["props"].setdefault(key, []).append((value, params))
    return components


def _pim_first(props: dict, key: str, default: str = "") -> str:
    values = props.get(key) or []
    return values[0][0] if values else default


def _pim_join(props: dict, key: str) -> str:
    return "; ".join(value for value, _ in props.get(key, []) if value)


def _read_ics(text: str) -> Table:
    events = _pim_components(text)
    if not events:
        raise ValueError("ICS 中没有找到 VEVENT / VTODO 等日历组件")
    headers = ["类型", "标题", "开始", "结束", "地点", "组织者",
               "参与者", "状态", "重复规则", "分类", "UID", "描述", "URL"]
    rows = []
    for comp in events:
        props = comp["props"]
        rows.append([
            comp["type"],
            _pim_first(props, "SUMMARY"),
            _pim_first(props, "DTSTART"),
            _pim_first(props, "DTEND") or _pim_first(props, "DUE"),
            _pim_first(props, "LOCATION"),
            _pim_first(props, "ORGANIZER"),
            _pim_join(props, "ATTENDEE"),
            _pim_first(props, "STATUS"),
            _pim_first(props, "RRULE"),
            _pim_join(props, "CATEGORIES"),
            _pim_first(props, "UID"),
            _pim_first(props, "DESCRIPTION"),
            _pim_first(props, "URL"),
        ])
    return Table(headers, rows)


def _vcard_name(props: dict) -> tuple[str, str, str]:
    """返回 (显示名, 姓, 名)；N 属性按 family;given;additional;prefix;suffix 排列。"""
    display = _pim_first(props, "FN")
    raw = _pim_first(props, "N")
    parts = raw.split(";") if raw else []
    family = parts[0] if len(parts) > 0 else ""
    given = parts[1] if len(parts) > 1 else ""
    if not display:
        display = " ".join(p for p in (given, family) if p).strip()
    return display, family, given


def _read_vcf(text: str) -> Table:
    cards = _pim_components(text)
    if not cards:
        raise ValueError("VCF 中没有找到 VCARD 名片")
    headers = ["姓名", "姓", "名", "组织", "职位", "电话", "邮箱",
               "地址", "网址", "生日", "备注", "UID"]
    rows = []
    for comp in cards:
        props = comp["props"]
        display, family, given = _vcard_name(props)
        org = _pim_first(props, "ORG").replace(";", " / ").strip(" /")
        rows.append([
            display, family, given, org, _pim_first(props, "TITLE"),
            _pim_join(props, "TEL"), _pim_join(props, "EMAIL"),
            _pim_join(props, "ADR"), _pim_join(props, "URL"),
            _pim_first(props, "BDAY"), _pim_first(props, "NOTE"),
            _pim_first(props, "UID"),
        ])
    return Table(headers, rows)


def _span_attr(value: object) -> int:
    try:
        span = int(value or 1)
    except (TypeError, ValueError):
        return 1
    return max(1, min(span, 1000))


class _TableHTMLParser(HTMLParser):
    """只抽第一张表：保留 colspan / rowspan，展开成交错网格。

    HTML 的 rowspan 会让后续行的列号整体左移；这里不直接拼行，而是先按
    “列 + 跨行占位”构造网格，最后再裁成等宽文本行。嵌套表格仍然忽略。
    """

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.depth = 0
        self.done = False
        self.rows: list[list[tuple[str, int, int]]] = []
        self.row: list[tuple[str, int, int]] | None = None
        self.cell: list[str] | None = None
        self.colspan = 1
        self.rowspan = 1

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
            values = dict(attrs)
            self.colspan = _span_attr(values.get("colspan"))
            self.rowspan = _span_attr(values.get("rowspan"))
        elif tag == "br" and self.cell is not None:
            self.cell.append("\n")

    def handle_data(self, data: str) -> None:
        if self.cell is not None and not self.done and self.depth == 1:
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
                self.row.append((text, self.colspan, self.rowspan))
            self.cell = None
            self.colspan = 1
            self.rowspan = 1
        elif tag == "tr" and self.row is not None:
            if any(text.strip() for text, _, _ in self.row):
                self.rows.append(self.row)
            self.row = None


def _expand_html_rows(
        raw_rows: list[list[tuple[str, int, int]]]) -> list[list[str]]:
    """把带 colspan / rowspan 的原始行展开成等宽网格。"""
    width = 0
    for raw in raw_rows:
        width = max(width, sum(cell[1] for cell in raw))
    pending: dict[int, tuple[int, str]] = {}
    grid: list[list[str]] = []
    for raw in raw_rows:
        row: list[str | None] = [None] * width
        for col in sorted(pending):
            if col >= len(row):
                row.extend([None] * (col + 1 - len(row)))
        # 先填上一行落下、仍在本行占位的跨行单元格。
        for col, (remaining, text) in list(pending.items()):
            row[col] = text
            if remaining <= 1:
                del pending[col]
            else:
                pending[col] = (remaining - 1, text)
        col = 0
        for text, colspan, rowspan in raw:
            while col < len(row) and row[col] is not None:
                col += 1
            need = col + colspan
            if need > len(row):
                row.extend([None] * (need - len(row)))
            row[col] = text
            for extra in range(1, colspan):
                row[col + extra] = ""
            if rowspan > 1:
                pending[col] = (rowspan - 1, text)
                for extra in range(1, colspan):
                    pending[col + extra] = (rowspan - 1, "")
            col += colspan
        grid.append(["" if value is None else value for value in row])
    return grid


def _read_html_table(text: str) -> Table:
    parser = _TableHTMLParser()
    parser.feed(text)
    parser.close()
    if not parser.rows:
        raise ValueError("HTML 中没有找到可转换的表格（<table>）")
    rows = _expand_html_rows(parser.rows)
    width = max(len(r) for r in rows)
    rows = [r + [""] * (width - len(r)) for r in rows]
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


# --------------------------------------------------------------------------
# 读：dBASE / FoxPro DBF（不依赖第三方解析器）
# --------------------------------------------------------------------------
# DBF 第 29 字节是语言驱动（LDID）；只映射常见代码页，未命中时按 cp1252。
_DBF_ENCODINGS = {
    0x01: "cp437", 0x02: "cp850", 0x03: "cp1252", 0x04: "cp10000",
    0x08: "cp865", 0x09: "cp437", 0x0A: "cp850", 0x0B: "cp437",
    0x0D: "cp437", 0x0E: "cp850", 0x0F: "cp437", 0x10: "cp850",
    0x11: "cp437", 0x12: "cp850", 0x13: "cp932", 0x14: "cp850",
    0x15: "cp437", 0x16: "cp850", 0x17: "cp865", 0x18: "cp437",
    0x19: "cp437", 0x1A: "cp850", 0x1B: "cp437", 0x1C: "cp863",
    0x1D: "cp850", 0x1F: "cp852", 0x22: "cp852", 0x23: "cp852",
    0x24: "cp860", 0x25: "cp850", 0x26: "cp866", 0x37: "cp850",
    0x40: "cp852", 0x4D: "cp936", 0x4E: "cp949", 0x4F: "cp950",
    0x50: "cp874", 0x57: "cp1257", 0x58: "cp1252", 0x59: "cp1252",
    0x64: "cp852", 0x65: "cp866", 0x66: "cp865", 0x67: "cp861",
    0x6A: "cp737", 0x6B: "cp857", 0x78: "cp950", 0x79: "cp949",
    0x7A: "cp936", 0x7B: "cp932", 0x7C: "cp874", 0x7D: "cp1255",
    0x7E: "cp1256", 0x96: "cp10007", 0x97: "cp10029", 0x98: "cp10006",
    0xC8: "cp1250", 0xC9: "cp1251", 0xCA: "cp1254", 0xCB: "cp1253",
    0xCC: "cp1257",
}


def _dbf_text(raw: bytes, encoding: str) -> str:
    return raw.decode(encoding, errors="replace").rstrip(" \x00")


def _dbf_number(raw: bytes) -> object:
    text = raw.decode("ascii", errors="ignore").strip()
    if not text:
        return None
    try:
        return float(text) if ("." in text or "e" in text.lower()) else int(text)
    except ValueError:
        return text


def _dbf_value(raw: bytes, ftype: str, decimals: int, encoding: str) -> object:
    """按 DBF 字段类型转值；备注/二进制只保留占位，不假装读出了内容。"""
    if ftype == "C":
        return _dbf_text(raw, encoding)
    if ftype in ("N", "F", "O"):
        return _dbf_number(raw)
    if ftype == "L":
        mark = raw[:1].upper()
        if mark in (b"T", b"Y"):
            return True
        if mark in (b"F", b"N"):
            return False
        return None
    if ftype == "D":
        text = raw.decode("ascii", errors="ignore").strip()
        if len(text) == 8 and text.isdigit():
            try:
                return date(int(text[:4]), int(text[4:6]), int(text[6:]))
            except ValueError:
                return None
        return None
    if ftype in ("I", "+"):
        return struct.unpack("<i", raw[:4])[0] if len(raw) >= 4 else None
    if ftype == "B":
        return struct.unpack("<d", raw[:8])[0] if len(raw) >= 8 else None
    if ftype == "Y":
        return struct.unpack("<q", raw[:8])[0] / 10000 if len(raw) >= 8 else None
    if ftype in ("T", "@"):
        if len(raw) < 8:
            return None
        julian, millis = struct.unpack("<II", raw[:8])
        if not julian:
            return None
        try:
            day = date.fromordinal(julian - 1721425)
        except (ValueError, OverflowError):
            return None
        seconds, ms = divmod(millis, 1000)
        if seconds >= 86400:
            return None
        return datetime.combine(
            day, time(seconds // 3600, (seconds // 60) % 60, seconds % 60, ms * 1000)
        )
    if ftype == "M":
        block = raw.decode("ascii", errors="ignore").strip()
        return f"[备注块 {block}]" if block.isdigit() else "[备注字段]"
    if ftype in ("G", "P"):
        return "[二进制字段]"
    # 未知类型按文本处理，尽量不丢列
    return _dbf_text(raw, encoding)


def _read_dbf(path: Path) -> Table:
    data = path.read_bytes()
    if len(data) < 33:
        raise ValueError("DBF 文件过短，缺少表头")
    header_len = int.from_bytes(data[8:10], "little")
    record_len = int.from_bytes(data[10:12], "little")
    count = int.from_bytes(data[4:8], "little")
    if header_len < 33 or header_len > len(data):
        raise ValueError("DBF 表头长度无效，文件可能损坏")
    if record_len < 1:
        raise ValueError("DBF 记录长度无效，文件可能损坏")

    encoding = _DBF_ENCODINGS.get(data[29], "cp1252")
    fields: list[tuple[str, str, int, int]] = []
    pos = 32
    while pos + 32 <= header_len and data[pos] != 0x0D:
        desc = data[pos:pos + 32]
        name = desc[:11].split(b"\x00", 1)[0].decode("ascii", "replace").strip()
        ftype = chr(desc[11]).upper()
        length = desc[16]
        decimals = desc[17]
        if name and length:
            fields.append((name, ftype, length, decimals))
        pos += 32
    if not fields:
        raise ValueError("DBF 中没有字段定义")

    actual_len = sum(length for _, _, length, _ in fields) + 1
    if record_len < actual_len:
        raise ValueError(
            f"DBF 记录长度与字段定义不一致（声明 {record_len}，字段合计 {actual_len}）"
        )

    rows: list[list[object]] = []
    for index in range(count):
        start = header_len + index * record_len
        if start + record_len > len(data):
            raise ValueError(f"DBF 记录不完整（第 {index + 1} 条超出文件末尾）")
        if data[start] == 0x2A:      # * 删除标记
            continue
        cursor = start + 1
        row: list[object] = []
        for _, ftype, length, decimals in fields:
            raw = data[cursor:cursor + length]
            cursor += length
            row.append(_dbf_value(raw, ftype, decimals, encoding))
        rows.append(row)
    return _normalize([name for name, _, _, _ in fields], rows)


# --------------------------------------------------------------------------
# 读：SQLite 单文件数据库（标准库 sqlite3，只读打开）
# --------------------------------------------------------------------------
def _sqlite_table_names(con) -> list[str]:
    rows = con.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name COLLATE NOCASE"
    ).fetchall()
    return [str(row[0]) for row in rows]


def _sqlite_quote(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sqlite_value(value: object) -> object:
    if isinstance(value, memoryview):
        value = value.tobytes()
    if isinstance(value, (bytes, bytearray)):
        return f"[BLOB {len(value)} 字节]"
    return value


def _read_sqlite(path: Path, preset: dict) -> Table:
    """读取一张表；默认第一张，preset["sheet"] 可指定表名。

    SQLite 是单文件多表数据库，而输出是单个表格文件，因此一次只取一张表。
    多表时保留 `sqlite_master` 的名字序，避免结果随文件内部页序变化。
    """
    import sqlite3

    uri = f"{path.resolve().as_uri()}?mode=ro"
    try:
        con = sqlite3.connect(uri, uri=True)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"SQLite 数据库无法打开：{exc}") from exc
    try:
        con.execute("PRAGMA query_only = ON")
        tables = _sqlite_table_names(con)
        if not tables:
            raise ValueError("SQLite 数据库中没有可读的数据表")
        requested = str(preset.get("sheet") or "").strip()
        if requested:
            table = next((name for name in tables if name == requested), None)
            if table is None:
                table = next(
                    (name for name in tables if name.casefold() == requested.casefold()),
                    None,
                )
            if table is None:
                preview = "、".join(tables[:12])
                more = " 等" if len(tables) > 12 else ""
                raise ValueError(
                    f"未找到数据表“{requested}”；可选：{preview}{more}"
                )
        else:
            table = tables[0]

        cursor = con.execute(f"SELECT * FROM {_sqlite_quote(table)}")
        headers = [str(item[0]) for item in (cursor.description or [])]
        rows = [
            [_sqlite_value(value) for value in row]
            for row in cursor.fetchall()
        ]
        return _normalize(headers, rows)
    except sqlite3.DatabaseError as exc:
        raise ValueError(f"SQLite 数据库损坏或无法读取：{exc}") from exc
    finally:
        con.close()


def _a1_to_rc(ref: str) -> tuple[int, int] | None:
    """`B3` → (3, 2)；只接受纯字母+数字，其它（绝对引用、整列）返回 None。"""
    letters = ""
    digits = ""
    for ch in ref:
        if ch.isalpha():
            if digits:
                return None
            letters += ch.upper()
        elif ch.isdigit():
            digits += ch
        else:
            return None
    if not letters or not digits:
        return None
    col = 0
    for ch in letters:
        col = col * 26 + (ord(ch) - 64)
    return int(digits), col


_XLSX_NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_XLSX_RID = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
_XLSX_REL = "{http://schemas.openxmlformats.org/package/2006/relationships}Relationship"


def _xlsx_merge_ranges(path: Path, sheet_name: str) -> list[tuple[int, int, int, int]]:
    """直接从 xlsx 包里的 sheet XML 读合并区，坐标 1-based。

    为什么不问 openpyxl 要：`read_only=True` 的工作表不解析合并区，而为了几个合并区
    把整本工作簿按非只读方式载进来，遇到几十万行的表会直接把内存吃掉。这里只解一层
    XML，代价与合并区数量成正比。
    """
    from xml.etree import ElementTree as ET
    from zipfile import ZipFile

    try:
        with ZipFile(path) as z:
            names = set(z.namelist())
            target = None
            if "xl/workbook.xml" in names:
                wb_xml = ET.fromstring(z.read("xl/workbook.xml"))
                rid = None
                for el in wb_xml.iter(_XLSX_NS + "sheet"):
                    if el.get("name") == sheet_name:
                        rid = el.get(_XLSX_RID)
                        break
                if rid and "xl/_rels/workbook.xml.rels" in names:
                    rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
                    for rel in rels.iter(_XLSX_REL):
                        if rel.get("Id") == rid:
                            target = rel.get("Target")
                            break
            if not target:
                return []
            target = target.lstrip("/")
            if not target.startswith("xl/"):
                target = "xl/" + target
            if target not in names:
                return []
            sheet_xml = ET.fromstring(z.read(target))
    except Exception:               # noqa: BLE001 - 合并区只是增强信息，读不到就当没有
        return []

    out: list[tuple[int, int, int, int]] = []
    for node in sheet_xml.iter(_XLSX_NS + "mergeCell"):
        ref = (node.get("ref") or "").strip()
        if ":" not in ref or " " in ref:
            continue
        head, tail = ref.split(":", 1)
        a = _a1_to_rc(head)
        b = _a1_to_rc(tail)
        if not a or not b:
            continue
        out.append((min(a[0], b[0]), min(a[1], b[1]),
                    max(a[0], b[0]), max(a[1], b[1])))
    return out


def _map_merges(ranges: list[tuple[int, int, int, int]],
                kept_rows: list[int], width: int) -> list[tuple[int, int, int, int]]:
    """把 1-based 原始坐标的合并区映射到 rows 下标（表头占 kept_rows[0]）。"""
    if not ranges or not kept_rows:
        return []
    header_row = kept_rows[0]
    out: list[tuple[int, int, int, int]] = []
    for r1, c1, r2, c2 in ranges:
        if r2 <= header_row:        # 整块在表头之上
            continue
        start = max(r1, header_row + 1)
        idx = [i for i, row in enumerate(kept_rows) if start <= row <= r2]
        if len(idx) < 2 and (c2 - c1) < 1:
            continue                # 单格既没跨行也没跨列，没有意义
        if not idx:
            continue
        d_r1, d_r2 = idx[0] - 1, idx[-1] - 1    # 减掉表头那一行
        d_c1, d_c2 = c1 - 1, c2 - 1
        if d_c1 >= width:
            continue
        d_c2 = min(d_c2, width - 1)
        if d_r1 < 0:
            continue
        if d_r2 < d_r1 or d_c2 < d_c1:
            continue
        out.append((d_r1, d_c1, d_r2, d_c2))
    return out


def _read_xlsx(path: Path, preset: dict) -> Table:
    sheet = preset.get("sheet")
    tables = _read_xlsx_workbook(path, [sheet] if sheet else None)
    if not tables:
        raise ValueError("工作表为空，没有可转换的表格内容")
    return tables[0][1]


def _read_xlsx_workbook(
    path: Path, wanted: list[str] | None = None
) -> list[tuple[str, Table]]:
    """读 xlsx 的一张或多张工作表，返回 [(表名, Table)]。

    `wanted` 为 None 表示按工作簿顺序读全部非空表；指定多张时顺序跟 `wanted` 走。
    每张表各自带公式、数字格式与合并区（都是旁路信息，纯数据目标用不上）。
    """
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # pragma: no cover - 依赖缺失时的提示
        raise RuntimeError("未安装 openpyxl，无法处理 xlsx（请先运行 安装依赖）") from exc

    # 第一遍不带 data_only：拿到公式原文与每格的数字格式；
    # 公式格的值在这一遍是 "=SUM(...)" 字符串，不能当结果用。
    wb = load_workbook(filename=str(path), read_only=True, data_only=False)
    raw_by: dict[str, list[list[object]]] = {}
    f_by: dict[str, list[list[str | None]]] = {}
    n_by: dict[str, list[list[str | None]]] = {}
    kept_by: dict[str, list[int]] = {}
    order: list[str] = []
    try:
        if wanted:
            missing = [name for name in wanted if name not in wb.sheetnames]
            if missing:
                raise ValueError(
                    f"工作表「{missing[0]}」不存在，可选：{'、'.join(wb.sheetnames)}"
                )
            names = list(wanted)
        else:
            active = (wb.active or wb.worksheets[0]).title if wb.worksheets else None
            names = list(wb.sheetnames)
            if active in names:                     # 活动表排最前，和以前的行为一致
                names.remove(active)
                names.insert(0, active)

        for name in names:
            ws = wb[name]
            raw: list[list[object]] = []
            formulas: list[list[str | None]] = []
            formats: list[list[str | None]] = []
            kept: list[int] = []
            for index, row in enumerate(ws.iter_rows(), start=1):
                if _is_blank_row([cell.value for cell in row]):
                    continue
                values: list[object] = []
                f_row: list[str | None] = []
                n_row: list[str | None] = []
                for cell in row:
                    value = cell.value
                    fmt = getattr(cell, "number_format", None)
                    n_row.append(None if fmt in (None, "General") else str(fmt))
                    if isinstance(value, str) and value.startswith("="):
                        f_row.append(value)
                        values.append(None)      # 结果稍后用缓存值补
                    else:
                        f_row.append(None)
                        values.append(value)
                raw.append(_trim_trailing_blank(values))
                formulas.append(_trim_trailing_blank(f_row))
                formats.append(_trim_trailing_blank(n_row))
                kept.append(index)
            raw_by[name] = raw
            f_by[name] = formulas
            n_by[name] = formats
            kept_by[name] = kept
            order.append(name)
    finally:
        wb.close()

    # 第二遍带 data_only：只为了拿公式格的缓存结算结果（Excel 保存时写进文件里）
    need_cache = [name for name in order
                  if any(any(f is not None for f in row) for row in f_by[name])]
    if need_cache:
        wb = load_workbook(filename=str(path), read_only=True, data_only=True)
        try:
            for name in need_cache:
                ws = wb[name] if name in wb.sheetnames else None
                if ws is None:
                    continue
                cached = [_trim_trailing_blank(list(r)) for r in ws.iter_rows(values_only=True)
                          if not _is_blank_row(r)]
                # 缓存遍不跳过表头判断，直接按第一遍的行序对齐：两边跳的是同一批空行
                for r, f_row in enumerate(f_by[name]):
                    if r >= len(cached) or not any(f is not None for f in f_row):
                        continue
                    for c, formula in enumerate(f_row):
                        if formula is not None and c < len(cached[r]):
                            raw_by[name][r][c] = cached[r][c]
        finally:
            wb.close()

    out: list[tuple[str, Table]] = []
    for name in order:
        raw = raw_by[name]
        if not raw:
            continue
        header = ["" if v is None else v for v in raw[0]]
        max_width = max(len(r) for r in raw)
        while len(header) < max_width:
            header.append("")
        table = _normalize(header, raw[1:])
        body_f = f_by[name][1:]
        body_n = n_by[name][1:]
        if any(any(f is not None for f in row) for row in body_f):
            table.formulas = _align_side(body_f, len(table.rows), len(table.headers))
        if any(any(f is not None for f in row) for row in body_n):
            table.formats = _align_side(body_n, len(table.rows), len(table.headers))
        merges = _map_merges(_xlsx_merge_ranges(path, name), kept_by[name],
                             len(table.headers))
        if merges:
            table.merges = merges
        out.append((name, table))
    return out


def _read_xls(path: Path, preset: dict) -> Table:
    """旧版 Excel（BIFF .xls）：用 xlrd 读缓存值，公式不求值。"""
    sheet_name = preset.get("sheet")
    tables = _read_xls_workbook(path, [sheet_name] if sheet_name else None)
    return tables[0][1]


def _read_xls_workbook(path: Path,
                       sheets: list[str] | None = None
                       ) -> list[tuple[str, Table]]:
    """整簿读 xls：每张 sheet 一份 Table，顺序与工作簿一致。"""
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
        if wb.nsheets == 0:
            raise ValueError("工作簿里没有工作表")
        names = wb.sheet_names()
        if sheets:
            missing = [n for n in sheets if n not in names]
            if missing:
                raise ValueError(
                    f"工作表「{missing[0]}」不存在，可选：{'、'.join(names)}"
                )
            picked = list(sheets)
        else:
            picked = names

        out: list[tuple[str, Table]] = []
        for name in picked:
            ws = wb.sheet_by_name(name)
            raw: list[list[object]] = []
            for r in range(ws.nrows):
                row: list[object] = []
                for c in range(ws.ncols):
                    cell = ws.cell(r, c)
                    row.append(_xls_cell(cell, wb.datemode))
                row = _trim_trailing_blank(row)
                if not _is_blank_row(row):
                    raw.append(row)
            out.append((name, _table_from_raw(raw)))
        return out
    finally:
        wb.release_resources()


def _table_from_raw(raw: list[list[object]]) -> Table:
    """[[表头…], [行…]…] → Table；空表直接报错。"""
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


def _ods_int(el: ET.Element, name: str, default: int = 1) -> int:
    """读 table: 命名空间下的整数属性，畸形值一律退回默认值。"""
    try:
        return max(1, int(el.get(_ods_tag(_ODS_TABLE, name), str(default))))
    except (TypeError, ValueError):
        return default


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
    sheet = preset.get("sheet")
    tables = _read_ods_workbook(path, [sheet] if sheet else None)
    return tables[0][1]


def _read_ods_workbook(path: Path,
                       sheets: list[str] | None = None
                       ) -> list[tuple[str, Table]]:
    """整簿读 ODS：按 content.xml 里 table:table 的顺序，每张表一份 Table。

    `sheets` 为空表示全部；指定名称时按给定顺序返回，缺一张就报可选列表。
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

    elements = root.findall(f".//{_ods_tag(_ODS_TABLE, 'table')}")
    if not elements:
        raise ValueError("ODS 中没有工作表")
    by_name = {el.get(_ods_tag(_ODS_TABLE, "name"), ""): el for el in elements}
    if sheets:
        missing = [n for n in sheets if n not in by_name]
        if missing:
            raise ValueError(
                f"工作表「{missing[0]}」不存在，可选：{'、'.join(by_name)}"
            )
        picked = [(name, by_name[name]) for name in sheets]
    else:
        picked = [(el.get(_ods_tag(_ODS_TABLE, "name")) or f"Sheet{index}",
                   el) for index, el in enumerate(elements, start=1)]

    out: list[tuple[str, Table]] = []
    for name, element in picked:
        out.append((name, _read_ods_table(element)))
    return out


def _read_ods_table(table) -> Table:
    """解析一张 <table:table> 元素成 Table。"""
    raw: list[list[object]] = []
    merges_raw: list[tuple[int, int, int, int]] = []   # (r1, c1, r2, c2) 1-based
    kept: list[int] = []                               # 保留行对应的原始 1-based 行号
    max_rows = 200_000
    for row_no, row in enumerate(table.iter(_ods_tag(_ODS_TABLE, "table-row")), start=1):
        try:
            row_repeat = max(1, int(row.get(
                _ods_tag(_ODS_TABLE, "number-rows-repeated"), "1")))
        except ValueError:
            row_repeat = 1
        values: list[object] = []
        col = 0
        for cell in row:
            tag = cell.tag
            if tag == _ods_tag(_ODS_TABLE, "covered-table-cell"):
                try:
                    repeat = max(1, int(cell.get(
                        _ods_tag(_ODS_TABLE, "number-columns-repeated"), "1")))
                except ValueError:
                    repeat = 1
                col += repeat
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
            # 合并区记在「左上角」那一格上，覆盖格由 covered-table-cell 表示。
            # 列号从 0 起，这里换成 1-based（与 xlsx 的 A1 口径、_map_merges 的入参一致）；
            # 重复列/重复行与合并同时出现时按单份处理，不猜展开后的坐标。
            span_cols = _ods_int(cell, "number-columns-spanned")
            span_rows = _ods_int(cell, "number-rows-spanned")
            if ((span_cols > 1 or span_rows > 1)
                    and row_repeat == 1 and repeat == 1):
                merges_raw.append((row_no, col + 1,
                                   row_no + span_rows - 1, col + span_cols))
            col += repeat
            # 防止畸形文件用超大的重复列数把内存打满
            values.extend([value] * min(repeat, 16_384 - len(values)))
        values = _trim_trailing_blank(values)
        if not values or _is_blank_row(values):
            continue
        # 空行不保留；重复行只在确实有内容时展开
        for _ in range(min(row_repeat, max_rows - len(raw))):
            kept.append(row_no)
            raw.append(list(values))
        if len(raw) >= max_rows:
            raise ValueError(f"工作表行数超过上限（{max_rows} 行）")

    if not raw:
        raise ValueError("工作表为空，没有可转换的表格内容")
    header = ["" if v is None else v for v in raw[0]]
    max_width = max(len(r) for r in raw)
    while len(header) < max_width:
        header.append("")
    table_obj = _normalize(header, raw[1:])
    merges = _map_merges(merges_raw, kept, len(table_obj.headers))
    if merges:
        table_obj.merges = merges
    return table_obj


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


def _write_html(table: Table, output: Path) -> None:
    """二维表 → 单文件 HTML：表头/单元格全部转义，不把源值当 HTML 拼。"""
    def cell(value: object, tag: str) -> str:
        return f"<{tag}>{html.escape(_to_text(value), quote=True)}</{tag}>"

    head = "".join(cell(value, "th") for value in table.headers)
    body = "".join(
        "<tr>" + "".join(cell(value, "td") for value in row) + "</tr>"
        for row in table.rows)
    title = html.escape(output.stem, quote=True)
    output.write_text(
        "<!doctype html>\n<html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
        f"<title>{title}</title>"
        "<style>body{font-family:-apple-system,Segoe UI,sans-serif;margin:24px;}"
        "table{border-collapse:collapse;min-width:320px;}"
        "th,td{border:1px solid #d0d7de;padding:6px 10px;text-align:left;}"
        "th{background:#f6f8fa;font-weight:600;}"
        "tr:nth-child(even) td{background:#fbfcfd;}</style></head><body>"
        f"<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>"
        "</body></html>\n",
        encoding="utf-8",
    )


def _xls_value(raw: object) -> object:
    """单元格值 → xlwt 能写的形态（BIFF8 文本上限 32767 字符）。"""
    value = _coerce_number(raw)
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False)
    elif isinstance(value, Decimal):
        value = float(value)
    elif isinstance(value, (datetime, date, time)):
        value = _iso(value)
    if isinstance(value, str):
        value = value[:32767]
    return value


def _unique_sheet_title(name: str, used: set[str]) -> str:
    """xls 工作表名与 xlsx 同规则（31 字符、禁 `[]:*?/\\`），重名加序号。

    ODS 与 xlsx 也走这条规则——这是**决定**，不是还没做：ODS/ODF 规范本身允许
    更长的表名，但这样产出的文件进了 Excel 会被截断甚至报错。用户拿到的产物
    通常要再进 Excel/LibreOffice/WPS 里改，能交换比「符合 ODF 上限」更重要，
    所以三处一律按 Excel 的口径裁。真需要长表名时可以只留在 ODS 内部处理，
    但那要另开一条参数（目前没有需求）。
    """
    base = _safe_sheet_title(name)
    title = base
    index = 2
    while title.lower() in used:
        suffix = f"_{index}"
        title = base[:31 - len(suffix)] + suffix
        index += 1
    used.add(title.lower())
    return title


# BIFF8 的硬上限：65536 行 × 256 列。行超了可以顺着往下翻页（多张表），
# 列超了没法「翻页」——一张表的列被切开就不再是可对照的表，只能报错。
_XLS_MAX_DATA_ROWS = 65535
_XLS_MAX_COLS = 256


def _slice_table(table: Table, start: int, stop: int) -> Table:
    """取 rows[start:stop] 一段；合并区只在整块落在区间内时保留，并平移行号。"""
    rows = table.rows[start:stop]
    formats = None
    if table.formats and len(table.formats) >= stop:
        # formats 与 rows 同形：外层是行，切的是行区间（不是每行的列）
        formats = table.formats[start:stop]
    merges = [(r1 - start, c1, r2 - start, c2)
              for r1, c1, r2, c2 in (table.merges or [])
              if r1 >= start and r2 < stop] or None
    return Table(table.headers, rows, None, formats, merges)


def _split_for_xls(name: str, table: Table) -> list[tuple[str, Table]]:
    """一行超 65535 的表按上限切开，返回若干 (表名, 子表)。

    第 1 段沿用原表名，其后依次 `名_2`、`名_3`；跨切口的合并区会被丢弃
    （两段各自负责自己的行，跨段的合并没法在单一工作表里表达）。
    """
    if len(table.headers) > _XLS_MAX_COLS:
        raise ValueError(
            f"xls 单表最多 {_XLS_MAX_COLS} 列（这张表有 {len(table.headers)} 列），"
            "请改用 xlsx，或先删掉不用的列再转")
    if len(table.rows) <= _XLS_MAX_DATA_ROWS:
        return [(name, table)]
    parts: list[tuple[str, Table]] = []
    for index, start in enumerate(range(0, len(table.rows), _XLS_MAX_DATA_ROWS), start=1):
        stop = min(start + _XLS_MAX_DATA_ROWS, len(table.rows))
        title = name if index == 1 else f"{name}_{index}"
        parts.append((title, _slice_table(table, start, stop)))
    return parts


def _split_note(source_count: int, written: list[str]) -> dict:
    """行超上限被切开时给一句备注；没切开返回空字典（不给成功任务加噪音）。"""
    if len(written) <= max(source_count, 1):
        return {}
    return {
        "note_code": "job.note_split_sheets",
        "note_params": {
            "sheets": len(written),
            "names": ", ".join(written),
        },
    }


def _xls_fill(ws, table: Table, job: Job, quiet: bool = False) -> None:
    """把一张表灌进给定 xls 工作表（表头样式、数字格式、合并、列宽）。"""
    import xlwt

    if len(table.rows) > _XLS_MAX_DATA_ROWS:      # 兜底：调用方应先切片
        raise ValueError(
            f"xls 单表最多 {_XLS_MAX_DATA_ROWS + 1} 行（含表头），请改用 xlsx 或拆分文件")

    header_style = xlwt.easyxf("font: bold on")
    widths = [max(_disp_width(h), 8) for h in table.headers]

    format_cache: dict[str, object] = {}

    def style_for(fmt: str):
        """按数字格式串取 xlwt 样式；xlwt 不认的格式串退回常规，不让整个文件写失败。"""
        cached = format_cache.get(fmt)
        if cached is not None:
            return cached
        try:
            style = xlwt.easyxf(num_format_str=fmt)
        except Exception:            # noqa: BLE001 - 任何格式串错误都只影响这一格
            style = None
        format_cache[fmt] = style
        return style

    for c, header in enumerate(table.headers):
        ws.write(0, c, str(header), header_style)

    # 合并区必须先算出来：xlwt 的 write_merge 内部也走 write，同一格写两次会抛
    # "Attempt to overwrite cell"，所以落在合并区里的格子要整块跳过，留到最后一次性
    # 用 write_merge 写（值和样式都带过去）。
    merge_blocks: list[tuple[int, int, int, int]] = []
    covered: set[tuple[int, int]] = set()
    for r1, c1, r2, c2 in (table.merges or []):
        if r2 + 1 > 65535 or c1 >= len(table.headers):
            continue
        c2 = min(c2, len(table.headers) - 1)
        if r1 >= len(table.rows):
            continue
        r2 = min(r2, len(table.rows) - 1)
        merge_blocks.append((r1, c1, r2, c2))
        for rr in range(r1, r2 + 1):
            for cc in range(c1, c2 + 1):
                covered.add((rr, cc))

    total = max(len(table.rows), 1)
    for r, row in enumerate(table.rows, 1):
        for c, raw in enumerate(row):
            if (r - 1, c) in covered:
                continue             # 交给 write_merge
            # xls 只搬「数字格式」：xlwt 写不出带缓存值的公式，硬写会让单元格在
            # 其他查看器里显示为空，所以公式格落盘的是它原来的结果值（raw）。
            fmt = (table.formats[r - 1][c]
                   if table.formats and r - 1 < len(table.formats)
                   and c < len(table.formats[r - 1]) else None)
            style = style_for(fmt) if fmt else None
            value = _xls_value(raw)
            if style is not None:
                ws.write(r, c, value, style)
            else:
                ws.write(r, c, value)
            if r <= 1000 and c < len(widths):
                widths[c] = max(widths[c], _disp_width(_to_text(value)))
        if not quiet and r % 2000 == 0:
            job.progress = round(40 + 50 * r / total, 1)

    for r1, c1, r2, c2 in merge_blocks:
        raw = (table.rows[r1][c1]
               if r1 < len(table.rows) and c1 < len(table.rows[r1]) else None)
        fmt = (table.formats[r1][c1]
               if table.formats and r1 < len(table.formats)
               and c1 < len(table.formats[r1]) else None)
        style = style_for(fmt) if fmt else None
        # style=None 会让 xlwt 内部的 write 拿到 None 样式而抛错，所以无样式时必须
        # 走默认参数版本，不能显式传 None。
        try:
            if style is None:
                ws.write_merge(r1 + 1, r2 + 1, c1, c2, _xls_value(raw))
            else:
                ws.write_merge(r1 + 1, r2 + 1, c1, c2, _xls_value(raw), style)
        except Exception:            # noqa: BLE001 - 单块合并失败不影响整表
            continue

    for c, width in enumerate(widths):
        ws.col(c).width = 256 * min(width + 2, 50)


def _write_xls_workbook(tables: list[tuple[str, Table]], output: Path,
                        job: Job) -> list[str]:
    """一次写多张工作表：xlsx → xls 时把整簿带进 BIFF8。

    返回实际写进文件的表名（按顺序）：行超 65535 被切开时这里比入参多，
    上层据此给一句「已拆成 N 张工作表」，否则用户只看到产物、不知道拆过。
    """
    try:
        import xlwt
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 xlwt，无法写出 xls（请先运行 安装依赖）") from exc

    if not tables:
        raise ValueError("没有可写出的工作表")
    # 先把超限的行摊成多张表，再统一建簿：这样 xls 这条路上「转不动」只剩
    # 列超限一种情况（列没法翻页），行超限对用户就是透明的。
    expanded: list[tuple[str, Table]] = []
    for name, table in tables:
        expanded.extend(_split_for_xls(name, table))
    wb = xlwt.Workbook(encoding="utf-8")
    used: set[str] = set()
    written: list[str] = []
    total = max(len(expanded), 1)
    for index, (name, table) in enumerate(expanded, start=1):
        title = _unique_sheet_title(name, used)
        ws = wb.add_sheet(title)
        written.append(title)
        _xls_fill(ws, table, job, quiet=True)
        job.progress = round(40 + 50 * index / total, 1)
    wb.save(str(output))
    return written


def _write_xls(table: Table, output: Path, job: Job) -> list[str]:
    """写出旧版 .xls（BIFF8）：xlwt 纯 Python，兼容 Excel 97-2003。"""
    return _write_xls_workbook([("数据", table)], output, job)


_ODS_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0" '
    'xmlns:style="urn:oasis:names:tc:opendocument:xmlns:style:1.0" '
    'xmlns:number="urn:oasis:names:tc:opendocument:xmlns:datastyle:1.0" '
    'xmlns:fo="urn:oasis:names:tc:opendocument:xmlns:xsl-fo-compatible:1.0"'
)

# ODS 的日期样式要逐段描述，不做通用格式串解析：只认下面这几种确定写法，
# 认不出就退回不带样式的数值，宁可丢格式也不写错格式。
_ODS_DATE_PATTERNS: dict[str, list[tuple[str, str]]] = {
    "yyyy-mm-dd": [("year", "long"), ("text", "-"), ("month", "long"),
                   ("text", "-"), ("day", "long")],
    "yyyy/mm/dd": [("year", "long"), ("text", "/"), ("month", "long"),
                   ("text", "/"), ("day", "long")],
    "yyyy-mm-dd hh:mm": [("year", "long"), ("text", "-"), ("month", "long"),
                         ("text", "-"), ("day", "long"), ("text", " "),
                         ("hours", "long"), ("text", ":"), ("minutes", "long")],
    "yyyy/mm/dd hh:mm": [("year", "long"), ("text", "/"), ("month", "long"),
                         ("text", "/"), ("day", "long"), ("text", " "),
                         ("hours", "long"), ("text", ":"), ("minutes", "long")],
}

_ODS_TOKEN_XML = {
    "year": '<number:year number:style="long"/>',
    "month": '<number:month number:style="long"/>',
    "day": '<number:day number:style="long"/>',
    "hours": '<number:hours number:style="long"/>',
    "minutes": '<number:minutes number:style="long"/>',
}


def _ods_decimals(fmt: str) -> int:
    """小数点后 `0`/`#` 的个数就是小数位。"""
    if "." not in fmt:
        return 0
    return sum(1 for ch in fmt.split(".", 1)[1] if ch in "0#")


def _ods_num_key(fmt: str | None) -> tuple | None:
    """把 Excel 格式串归约成可判等的键；认不出返回 None（该格不写样式）。"""
    if not fmt:
        return None
    first = re.sub(r"\[[^\]]*\]", "", str(fmt).split(";")[0]).replace('"', "").strip()
    if not first:
        return None
    plain = first.lower().replace(" ", "")
    if plain in _ODS_DATE_PATTERNS:
        return ("date", plain)
    if "%" in first:
        return ("percentage", _ods_decimals(first), "," in first)
    if re.search(r"[0#]", first):
        # 货币符号或字母混排（如 "¥#,##0.00"、"0.00 kg"）不猜，避免把金额写成裸数字样式
        if re.search(r"[\$¥€£§@]", first) or re.search(r"[a-z]", plain):
            return None
        return ("number", _ods_decimals(first), "," in first)
    return None


def _ods_style_xml(key: tuple, name: str, cell_name: str) -> str:
    """按归约后的键生成 number-style 定义与引用它的 table-cell 样式。"""
    kind = key[0]
    grouping_attr = ' number:grouping="true"' if key[-1] and kind != "date" else ""
    if kind == "date":
        body = "".join(
            f"<number:text>{escape(tok[1])}</number:text>" if tok[0] == "text"
            else _ODS_TOKEN_XML[tok[0]]
            for tok in _ODS_DATE_PATTERNS[key[1]]
        )
        data_style = f'<number:date-style style:name="{name}">{body}</number:date-style>'
    elif kind == "percentage":
        _, decimals, _grouping = key
        data_style = (
            f'<number:percentage-style style:name="{name}">'
            f'<number:number number:decimal-places="{decimals}" '
            'number:min-integer-digits="1"'
            f"{grouping_attr}/>"
            "<number:text>%</number:text></number:percentage-style>"
        )
    else:
        _, decimals, _grouping = key
        data_style = (
            f'<number:number-style style:name="{name}">'
            f'<number:number number:decimal-places="{decimals}" '
            'number:min-integer-digits="1"'
            f"{grouping_attr}/>"
            "</number:number-style>"
        )
    cell_style = (
        f'<style:style style:name="{cell_name}" style:family="table-cell" '
        f'style:data-style-name="{name}"/>'
    )
    return data_style + cell_style


def _ods_cell(value: object, header: bool = False, style: str | None = None,
              span: tuple[int, int] | None = None) -> str:
    attrs = ""
    if header:
        attrs += ' table:style-name="ce-header"'
    elif style:
        attrs += f' table:style-name="{style}"'
    if span:
        ncols, nrows = span
        if ncols > 1:
            attrs += f' table:number-columns-spanned="{ncols}"'
        if nrows > 1:
            attrs += f' table:number-rows-spanned="{nrows}"'
    if value is None or (isinstance(value, str) and not value):
        return f"<table:table-cell{attrs}/>"
    if isinstance(value, bool):
        text = "true" if value else "false"
        return (f'<table:table-cell{attrs} office:value-type="boolean" '
                f'office:boolean-value="{text}"><text:p>{text}</text:p>'
                "</table:table-cell>")
    if isinstance(value, (int, float, Decimal)) and not isinstance(value, bool):
        number = float(value) if isinstance(value, Decimal) else value
        text = _to_text(number)
        return (f'<table:table-cell{attrs} office:value-type="float" '
                f'office:value="{text}"><text:p>{text}</text:p>'
                "</table:table-cell>")
    text = _to_text(value)
    paragraphs = text.split("\n") or [""]
    inner = "</text:p><text:p>".join(escape(p) for p in paragraphs)
    return (f'<table:table-cell{attrs} office:value-type="string">'
            f"<text:p>{inner}</text:p></table:table-cell>")


def _write_ods_workbook(tables: list[tuple[str, Table]], output: Path,
                        job: Job) -> None:
    """写出 ODS：直接生成 OpenDocument 包，不依赖 LibreOffice / odfpy。

    多张工作表、合并区、常用数字格式（整数/小数/千分位/百分比/日期）一并写出；
    认不出的格式串只丢样式，不动数值本身。
    """
    if not tables:
        raise ValueError("没有可写出的工作表")

    styles_by_key: dict[tuple, tuple[str, str]] = {}
    style_defs: list[str] = []

    def cell_style(fmt: str | None) -> str | None:
        key = _ods_num_key(fmt)
        if key is None:
            return None
        hit = styles_by_key.get(key)
        if hit is None:
            index = len(styles_by_key) + 1
            name, cell_name = f"ce-n{index}", f"ce-c{index}"
            style_defs.append(_ods_style_xml(key, name, cell_name))
            hit = (name, cell_name)
            styles_by_key[key] = hit
        return hit[1]

    sheets: list[str] = []
    used_titles: set[str] = set()
    total = max(len(tables), 1)
    for index, (name, table) in enumerate(tables, start=1):
        title = escape(_unique_sheet_title(name, used_titles))
        width = max(1, len(table.headers), max((len(r) for r in table.rows), default=1))
        rows: list[str] = []
        header_cells = "".join(_ods_cell(h, header=True) for h in table.headers)
        rows.append(f"<table:table-row>{header_cells}</table:table-row>")

        merges = [m for m in (table.merges or []) if m[0] >= 0]
        anchors: dict[tuple[int, int], tuple[int, int]] = {}
        covered: set[tuple[int, int]] = set()
        for r1, c1, r2, c2 in merges:
            if r1 >= len(table.rows) or c1 >= len(table.headers):
                continue
            r2 = min(r2, len(table.rows) - 1)
            c2 = min(c2, len(table.headers) - 1)
            if r2 < r1 or c2 < c1:
                continue
            anchors[(r1, c1)] = (c2 - c1 + 1, r2 - r1 + 1)
            for rr in range(r1, r2 + 1):
                for cc in range(c1, c2 + 1):
                    if (rr, cc) != (r1, c1):
                        covered.add((rr, cc))

        row_total = max(len(table.rows), 1)
        for r, row in enumerate(table.rows):
            cells: list[str] = []
            for c in range(width):
                if (r, c) in covered:
                    cells.append("<table:covered-table-cell/>")
                    continue
                value = row[c] if c < len(row) else None
                fmt = (table.formats[r][c]
                       if table.formats and r < len(table.formats)
                       and c < len(table.formats[r]) else None)
                cells.append(_ods_cell(value, style=cell_style(fmt),
                                       span=anchors.get((r, c))))
            rows.append(f"<table:table-row>{''.join(cells)}</table:table-row>")
            if (r + 1) % 2000 == 0:
                job.progress = round(40 + 50 * index / total * (r + 1) / row_total, 1)
        sheets.append(
            f'<table:table table:name="{title}">'
            f'<table:table-column table:number-columns-repeated="{width}"/>'
            + "".join(rows)
            + "</table:table>"
        )
        job.progress = round(40 + 50 * index / total, 1)

    content = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"<office:document-content {_ODS_NS} office:version=\"1.2\">"
        "<office:body><office:spreadsheet>"
        + "".join(sheets)
        + "</office:spreadsheet></office:body>"
        "</office:document-content>"
    )
    styles = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f"<office:document-styles {_ODS_NS} office:version=\"1.2\">"
        "<office:styles>"
        '<style:style style:name="ce-header" style:family="table-cell">'
        '<style:text-properties fo:font-weight="bold" fo:color="#ffffff"/>'
        '<style:table-cell-properties fo:background-color="#0f6e56"/>'
        "</style:style>"
        + "".join(style_defs)
        + "</office:styles></office:document-styles>"
    )
    manifest = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<manifest:manifest xmlns:manifest="urn:oasis:names:tc:opendocument:'
        'xmlns:manifest:1.0" manifest:version="1.2">'
        '<manifest:file-entry manifest:full-path="/" '
        'manifest:media-type="application/vnd.oasis.opendocument.spreadsheet"/>'
        '<manifest:file-entry manifest:full-path="content.xml" '
        'manifest:media-type="text/xml"/>'
        '<manifest:file-entry manifest:full-path="styles.xml" '
        'manifest:media-type="text/xml"/>'
        "</manifest:manifest>"
    )

    try:
        with zipfile.ZipFile(output, "w") as zf:
            # mimetype 必须是第一个条目且不压缩，LibreOffice 靠它识别 ODS
            info = zipfile.ZipInfo("mimetype")
            info.compress_type = zipfile.ZIP_STORED
            zf.writestr(info, "application/vnd.oasis.opendocument.spreadsheet")
            zf.writestr("content.xml", content, zipfile.ZIP_DEFLATED)
            zf.writestr("styles.xml", styles, zipfile.ZIP_DEFLATED)
            zf.writestr("META-INF/manifest.xml", manifest, zipfile.ZIP_DEFLATED)
    except OSError as exc:
        raise RuntimeError(f"写出 ODS 失败：{exc}") from exc


def _write_ods(table: Table, output: Path, job: Job) -> None:
    """单表写出 ODS（其它来源走这里）。"""
    _write_ods_workbook([("数据", table)], output, job)




def _disp_width(text: str) -> int:
    return sum(2 if ord(c) > 127 else 1 for c in text)


# --------------------------------------------------------------------------
# 写：Table → PDF（PyMuPDF 直排，不经过 xlsx / LibreOffice）
# --------------------------------------------------------------------------
_PDF_MARGIN = 36.0          # 页边距 0.5 英寸
_PDF_MIN_COL = 42.0         # 单列最小宽度，太窄会一字一行
_PDF_MAX_NATURAL = 60       # 参与列宽计算的显示宽度上限，避免单列吃满整页
_PDF_PAD = 3.0              # 单元格内边距
_PDF_FONT = "china-s"       # MuPDF 内置简体中文字体，不需要外部字体文件


def _pdf_text_size(text: str, font_size: float) -> float:
    """文本宽度估算：CJK 记一个字号宽，ASCII 记半个字号。

    逐字符调 fitz.get_text_length 在万行表上会明显变慢，这里用与
    _disp_width 一致的宽度模型估算；换行后仍会按实际宽度做一次收紧。
    """
    return sum(font_size if ord(c) > 127 else font_size * 0.52 for c in text)


def _pdf_wrap(text: str, font_size: float, width: float) -> list[str]:
    """按可用宽度折行：先按词断，词本身超宽再逐字符断。"""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    out: list[str] = []
    for raw_line in text.split("\n"):
        if not raw_line:
            out.append("")
            continue
        line = ""
        for word in re.split(r"(\s+)", raw_line):
            if not word:
                continue
            if _pdf_text_size(line + word, font_size) <= width:
                line += word
                continue
            if line.strip():
                out.append(line.rstrip())
                line = ""
            if word.isspace():
                continue
            # 单个词比整列还宽：逐字符切开
            for ch in word:
                if _pdf_text_size(line + ch, font_size) <= width or not line:
                    line += ch
                else:
                    out.append(line)
                    line = ch
        out.append(line.rstrip())
    return out or [""]


def _pdf_columns(table: Table) -> list[float]:
    """按内容自然宽度分配列宽（相对比例，调用方再乘可用宽度）。"""
    naturals: list[float] = []
    for index, header in enumerate(table.headers):
        widest = min(_disp_width(str(header)), _PDF_MAX_NATURAL)
        for row in table.rows:
            if index < len(row):
                widest = max(widest, min(_disp_width(_to_text(row[index])),
                                         _PDF_MAX_NATURAL))
        naturals.append(max(float(widest), 6.0))
    return naturals


def _write_pdf(table: Table, output: Path, job: Job) -> None:
    """CSV / TSV / JSON 等二维表 → PDF：PyMuPDF 直接排版。

    不再走「→ xlsx → LibreOffice → PDF」两跳：没有 LibreOffice 的机器
    也能出 PDF，且不用落一个中间表格文件。表头在每页重复，长单元格折行，
    行高随折行数增长，超出页面自动分页。
    """
    try:
        try:
            import pymupdf as fitz  # type: ignore
        except ImportError:
            import fitz  # type: ignore
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("写出 PDF 需要 PyMuPDF（请先运行 安装依赖）") from exc

    preset = job.preset or {}
    landscape = str(preset.get("pdf_landscape") or "").strip().lower() in (
        "1", "true", "yes", "on")
    raw_size = preset.get("pdf_font_size") or preset.get("font_size") or "8"
    try:
        font_size = float(str(raw_size))
    except ValueError as exc:
        raise RuntimeError(f"PDF 字号必须是数字，当前：{raw_size}") from exc
    if font_size < 5 or font_size > 20:
        raise RuntimeError("PDF 字号需在 5-20 之间。")

    width, height = (842.0, 595.0) if landscape else (595.0, 842.0)
    usable = width - 2 * _PDF_MARGIN
    line_h = font_size * 1.45
    row_pad = _PDF_PAD if font_size <= 10 else _PDF_PAD + 1.0
    header_size = min(font_size + 0.5, 12.0)

    naturals = _pdf_columns(table)
    total = sum(naturals) or 1.0
    col_widths = [usable * n / total for n in naturals]
    # 极窄列吸收不了内容：从最宽列匀一点过来，保证每列都能出字
    deficit = sum(max(0.0, _PDF_MIN_COL - w) for w in col_widths)
    if deficit > 0 and max(col_widths) > _PDF_MIN_COL + deficit:
        donor = max(range(len(col_widths)), key=lambda i: col_widths[i])
        for i, w in enumerate(col_widths):
            if w < _PDF_MIN_COL:
                col_widths[i] = _PDF_MIN_COL
        col_widths[donor] -= deficit

    doc = fitz.open()
    page = doc.new_page(width=width, height=height)
    y = _PDF_MARGIN

    def draw_header() -> float:
        nonlocal page, y
        cells = [_pdf_wrap(str(h), header_size, col_widths[i] - 2 * _PDF_PAD)
                 for i, h in enumerate(table.headers)]
        lines = max((len(c) for c in cells), default=1)
        box_h = lines * header_size * 1.45 + 2 * row_pad
        page.draw_rect(fitz.Rect(_PDF_MARGIN, y, width - _PDF_MARGIN, y + box_h),
                       color=None, fill=(0.06, 0.43, 0.34), width=0)
        x = _PDF_MARGIN
        for i, cell in enumerate(cells):
            text_y = y + row_pad + header_size
            for piece in cell:
                page.insert_text((x + _PDF_PAD, text_y), piece,
                                 fontname=_PDF_FONT, fontsize=header_size,
                                 color=(1, 1, 1))
                text_y += header_size * 1.45
            x += col_widths[i]
        y += box_h
        return box_h

    draw_header()

    body_rows = 0
    for row_index, row in enumerate(table.rows):
        cells = []
        for i in range(len(table.headers)):
            raw = row[i] if i < len(row) else None
            cells.append(_pdf_wrap(_to_text(raw), font_size,
                                   col_widths[i] - 2 * _PDF_PAD))
        lines = max((len(c) for c in cells), default=1)
        box_h = lines * line_h + 2 * row_pad
        if y + box_h > height - _PDF_MARGIN:
            page = doc.new_page(width=width, height=height)
            y = _PDF_MARGIN
            draw_header()
        if row_index % 2 == 1:
            page.draw_rect(
                fitz.Rect(_PDF_MARGIN, y, width - _PDF_MARGIN, y + box_h),
                color=None, fill=(0.95, 0.97, 0.96), width=0)
        x = _PDF_MARGIN
        for i, cell in enumerate(cells):
            text_y = y + row_pad + font_size
            for piece in cell:
                page.insert_text((x + _PDF_PAD, text_y), piece,
                                 fontname=_PDF_FONT, fontsize=font_size,
                                 color=(0.1, 0.1, 0.12))
                text_y += line_h
            x += col_widths[i]
        # 行分隔线：只画横线，表格更轻
        page.draw_line(fitz.Point(_PDF_MARGIN, y + box_h),
                       fitz.Point(width - _PDF_MARGIN, y + box_h),
                       color=(0.82, 0.85, 0.84), width=0.4)
        y += box_h
        body_rows += 1
        if table.rows:
            job.progress = 40.0 + 55.0 * body_rows / len(table.rows)

    # 竖线只画一次（沿列边界），避免每行重复画
    x = _PDF_MARGIN
    for w in col_widths[:-1]:
        x += w
        page.draw_line(fitz.Point(x, _PDF_MARGIN),
                       fitz.Point(x, y), color=(0.82, 0.85, 0.84), width=0.4)

    doc.set_metadata({"producer": "万象 OmniForm", "title": output.name})
    output.parent.mkdir(parents=True, exist_ok=True)
    doc.save(str(output), garbage=3, deflate=True)
    doc.close()
    job.progress = 100.0


def _write_xlsx(table: Table, output: Path, job: Job) -> None:
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 openpyxl，无法写出 xlsx（请先运行 安装依赖）") from exc

    wb = Workbook()
    ws = wb.active
    ws.title = "数据"
    _xlsx_fill(ws, table, job)
    wb.save(output)
    wb.close()


def _write_xlsx_workbook(tables: list[tuple[str, Table]], output: Path,
                         job: Job) -> None:
    """一次写多张工作表：xlsx → xlsx 重存时把所有表都带上。"""
    try:
        from openpyxl import Workbook
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("未安装 openpyxl，无法写出 xlsx（请先运行 安装依赖）") from exc

    if not tables:
        raise ValueError("没有可写出的工作表")
    wb = Workbook()
    wb.remove(wb.active)
    total = max(len(tables), 1)
    for index, (name, table) in enumerate(tables, start=1):
        ws = wb.create_sheet(title=_safe_sheet_title(name))
        _xlsx_fill(ws, table, job, quiet=True)
        job.progress = round(40 + 50 * index / total, 1)
    wb.save(output)
    wb.close()


def _safe_sheet_title(name: str) -> str:
    """Excel 工作表名不允许 `[]:*?/\\` 且最长 31 字符，越界就替换成下划线。

    三处（xls / xlsx / ods）共用：见 _unique_sheet_title 里「为什么 ODS 也裁」的说明。
    """
    cleaned = "".join("_" if ch in "[]:*?/\\" else ch for ch in (name or "")).strip()
    cleaned = cleaned[:31] or "数据"
    return cleaned


def _xlsx_fill(ws, table: Table, job: Job, quiet: bool = False) -> None:
    """把一张表灌进给定工作表（表头样式、格式、公式、合并、列宽、筛选）。"""
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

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
            formula = (table.formulas[r - 2][c - 1]
                       if table.formulas and r - 2 < len(table.formulas)
                       and c - 1 < len(table.formulas[r - 2]) else None)
            fmt = (table.formats[r - 2][c - 1]
                   if table.formats and r - 2 < len(table.formats)
                   and c - 1 < len(table.formats[r - 2]) else None)
            if formula:
                # 公式原文直接写进单元格：openpyxl 存的是公式、Excel 打开时自己算
                cell = ws.cell(row=r, column=c, value=str(formula))
                if fmt:
                    cell.number_format = fmt
                continue
            value = _coerce_number(raw)
            if isinstance(value, Decimal):
                value = float(value)
            if isinstance(value, (datetime, date, time)):
                value = _iso(value)
            elif isinstance(value, (dict, list)):
                value = json.dumps(value, ensure_ascii=False)
            cell = ws.cell(row=r, column=c, value=value)
            if fmt:
                cell.number_format = fmt
            # 防公式注入：危险前缀的文本一律按字符串写入，不交给 Excel 求值
            if isinstance(value, str) and _guard_formula(value) != value:
                cell.data_type = "s"
            if r <= 1000 and c <= len(widths):
                widths[c - 1] = max(widths[c - 1], _disp_width(_to_text(value)))
        if not quiet and r % 2000 == 0:
            job.progress = round(40 + 50 * r / total, 1)

    for r1, c1, r2, c2 in (table.merges or []):
        try:
            ws.merge_cells(start_row=r1 + 2, start_column=c1 + 1,
                           end_row=r2 + 2, end_column=c2 + 1)
        except Exception:            # noqa: BLE001 - 越界或重叠只丢这一块合并
            continue

    for i, w in enumerate(widths, 1):
        ws.column_dimensions[get_column_letter(i)].width = min(w + 2, 50)
    if table.headers:
        last_col = get_column_letter(len(table.headers))
        ws.auto_filter.ref = f"A1:{last_col}{len(table.rows) + 1}"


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
            # 整簿重存：xlsx / xls / ods 之间互转、且没指定工作表时，
            # 把全部工作表一起带走（三边的读写函数都按整簿实现了）。
            # 指定了 --sheet 就退化成"只留那一张"，因为用户明确要的是一张表。
            workbook_exts = ("xlsx", "xls", "ods")
            if (src_ext in workbook_exts and target_ext in workbook_exts
                    and not preset.get("sheet")):
                tables = self._read_workbook(job, src_ext)
                if not tables:
                    return Result.failure("工作表为空，没有可转换的表格内容")
                job.progress = 40.0
                if target_ext == "xlsx":
                    _write_xlsx_workbook(tables, Path(output), job)
                    return Result.success(Path(output))
                if target_ext == "xls":
                    written = _write_xls_workbook(tables, Path(output), job)
                    return Result.success(
                        Path(output), **_split_note(len(tables), written))
                _write_ods_workbook(tables, Path(output), job)
                return Result.success(Path(output))
            table = self._read(job, src_ext, preset)
            job.progress = 40.0
            note = self._write(table, Path(output), target_ext, job)
        except Exception as exc:
            return Result.failure(f"表格转换出错：{exc}")
        return Result.success(Path(output), **(note or {}))

    # ---- 读 ----
    def _read_workbook(self, job: Job, src_ext: str) -> list:
        """整簿读：xlsx / xls / ods → [(表名, Table)]。"""
        path = job.primary_source
        if src_ext == "xlsx":
            return _read_xlsx_workbook(path, None)
        if src_ext == "xls":
            return _read_xls_workbook(path, None)
        return _read_ods_workbook(path, None)

    def _read(self, job: Job, src_ext: str, preset: dict) -> Table:
        path = job.primary_source
        if src_ext == "xlsx":
            return _read_xlsx(path, preset)
        if src_ext == "xls":
            return _read_xls(path, preset)
        if src_ext == "ods":
            return _read_ods(path, preset)
        if src_ext == "dbf":
            return _read_dbf(path)
        if src_ext == "sqlite":
            return _read_sqlite(path, preset)
        if src_ext == "avro":
            headers, rows = read_avro(path)
            return _normalize(headers, rows)
        if src_ext in ("parquet", "orc"):
            from .columnar import read_orc, read_parquet

            return read_parquet(path) if src_ext == "parquet" else read_orc(path)
        text = decode_text(path.read_bytes())
        if src_ext == "csv":
            return _read_delimited(text, None)
        if src_ext == "tsv":
            return _read_delimited(text, "\t")
        if src_ext == "json":
            return _read_json(text)
        if src_ext in ("jsonl", "ndjson"):
            return _read_jsonl(text)
        if src_ext == "ics":
            return _read_ics(text)
        if src_ext == "vcf":
            return _read_vcf(text)
        if src_ext == "md":
            return _read_markdown_table(text)
        if src_ext == "html":
            return _read_html_table(text)
        raise ValueError(f"不支持读取 .{src_ext} 文件")

    # ---- 写 ----
    def _write(self, table: Table, output: Path, target_ext: str,
               job: Job) -> dict:
        """写出一张表；只有会拆表的 xls 路径返回备注，其余返回空字典。"""
        if target_ext == "csv":
            _write_delimited(table, output, ",", job)
        elif target_ext == "tsv":
            _write_delimited(table, output, "\t", job)
        elif target_ext in ("json", "jsonl"):
            _write_json(table, output, lines=(target_ext == "jsonl"))
        elif target_ext == "xlsx":
            _write_xlsx(table, output, job)
        elif target_ext == "xls":
            return _split_note(1, _write_xls(table, output, job))
        elif target_ext == "ods":
            _write_ods(table, output, job)
        elif target_ext == "md":
            _write_markdown(table, output)
        elif target_ext == "html":
            _write_html(table, output)
        elif target_ext == "pdf":
            _write_pdf(table, output, job)
        elif target_ext == "avro":
            write_avro(table.headers, table.rows, output)
        elif target_ext in ("parquet", "orc"):
            from .columnar import write_orc, write_parquet

            (write_parquet if target_ext == "parquet" else write_orc)(
                table.headers, table.rows, output
            )
        else:
            raise ValueError(f"不支持写出 .{target_ext} 文件")
        return {}
