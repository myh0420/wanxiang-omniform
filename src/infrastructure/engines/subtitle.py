"""字幕引擎：SRT / WebVTT / ASS 互转。

只做“文本字幕”的格式转换，不处理位图字幕（PGS/DVD），也不负责把字幕
混流进视频。解析时统一成 Cue 列表，输出时再按目标格式重新编号和排版，
避免直接做字符串替换导致时间轴错位。
"""
from __future__ import annotations

import html
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path

from domain.model import Job, Result


class _SubtitleProblem(Exception):
    pass


@dataclass
class _Cue:
    start: float
    end: float
    text: str
    # ASS 的 \an1-9 位置。0 表示没有指定，输出时按各格式的默认位置处理
    align: int = 0


_TIME_RE = re.compile(r"^\s*(\d+):(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?\s*$")
_SHORT_TIME_RE = re.compile(r"^\s*(\d{1,2}):(\d{1,2})(?:[.,](\d{1,3}))?\s*$")
_ASS_TAG_RE = re.compile(r"\{[^}]*\}")

# ASS 的粗体/斜体/下划线/颜色/位置 → SRT·VTT 能表达的部分：
# b/i/u 用内联标签，颜色用 <c.rrggbb> 类（VTT 有 STYLE 块着色，SRT 剥掉），
# 位置用 \anN 记在 cue 上（SRT 回写成 {\anN}，VTT 转成 cue settings）。
_ASS_STYLE_KEYS = ("bold", "italic", "underline")
_ASS_DEFAULT_STYLE = {"bold": False, "italic": False, "underline": False,
                      "colour": "", "align": 2}
_VTT_LINE = {1: "90%", 2: "90%", 3: "90%", 4: "50%", 5: "50%", 6: "50%",
             7: "0%", 8: "0%", 9: "0%"}
_VTT_ALIGN = {1: "left", 2: "center", 3: "right", 4: "left", 5: "center",
              6: "right", 7: "left", 8: "center", 9: "right"}
_SRT_COLOUR_RE = re.compile(r"</?c(\.[0-9a-fA-F]{6})?>")
# SRT 里被各家工具塞进来的 ASS 定位覆盖标签（{\an1}…{\an9}）：读进来当对齐用，不要留在正文里
_SRT_AN_RE = re.compile(r"\{\\an([1-9])\}")


def _ass_colour(raw: str) -> str:
    """ASS 颜色（&HAABBGGRR / &HBBGGRR / #RRGGBB）→ #rrggbb，认不出返回空。

    白色是 ASS 的默认主色，当作"没有指定颜色"，否则整条字幕都会被包一层
    没有意义的 <c.ffffff>，SRT 里剥掉、VTT 里刷满 STYLE 声明。
    """
    text = (raw or "").strip()
    if text.startswith("#"):
        digits = re.sub(r"[^0-9a-fA-F]", "", text)[:6]
        value = f"#{digits.lower()}" if len(digits) == 6 else ""
    else:
        digits = re.sub(r"[^0-9a-fA-F]", "", text.replace("&", "").lstrip("Hh"))
        if len(digits) < 6:
            return ""
        bgr = digits[-6:]
        value = "#" + (bgr[4:6] + bgr[2:4] + bgr[0:2]).lower()
    return "" if value in ("", "#ffffff") else value


def _ass_flag(raw: object) -> bool:
    """ASS 的布尔字段：-1 为开，0 为关（个别工具写 1 / true）。"""
    text = str(raw if raw is not None else "0").strip().lower()
    if text in ("", "0", "false", "no"):
        return False
    try:
        return int(float(text)) != 0
    except ValueError:
        return True


def _ass_style_state(row: dict) -> dict:
    return {
        "bold": _ass_flag(row.get("Bold")),
        "italic": _ass_flag(row.get("Italic")),
        "underline": _ass_flag(row.get("Underline")),
        "colour": _ass_colour(str(row.get("PrimaryColour") or "")),
        "align": _ass_align(str(row.get("Alignment") or "")),
    }


def _ass_align(raw: str) -> int:
    try:
        value = int(float(str(raw).strip()))
    except ValueError:
        return 2
    return value if 1 <= value <= 9 else 2


def _ass_styles(lines: list[str]) -> dict[str, dict]:
    """读 [V4+ Styles]：整条字幕的粗体、颜色、对齐常常写在样式里而不是行内。"""
    styles: dict[str, dict] = {}
    in_styles = False
    fields: list[str] = []
    for line in lines:
        stripped = line.strip()
        lowered = stripped.lower()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_styles = lowered.startswith("[v4")
            continue
        if not in_styles:
            continue
        if lowered.startswith("format:"):
            fields = [p.strip() for p in stripped.split(":", 1)[1].split(",")]
            continue
        if lowered.startswith("style:") and fields:
            values = stripped.split(":", 1)[1].split(",", len(fields) - 1)
            row = dict(zip(fields, values, strict=False))
            name = str(row.get("Name") or "Default").strip()
            styles[name or "Default"] = _ass_style_state(row)
    return styles


def _open_tags(state: dict) -> str:
    tags = ""
    if state["colour"]:
        tags += f"<c.{state['colour'].lstrip('#')}>"
    if state["underline"]:
        tags += "<u>"
    if state["italic"]:
        tags += "<i>"
    if state["bold"]:
        tags += "<b>"
    return tags


def _close_tags(state: dict) -> str:
    tags = ""
    if state["bold"]:
        tags += "</b>"
    if state["italic"]:
        tags += "</i>"
    if state["underline"]:
        tags += "</u>"
    if state["colour"]:
        tags += "</c>"
    return tags


def _apply_ass_command(command: str, state: dict) -> int | None:
    """应用一条 \\xxx 覆盖标签；返回新的对齐值（没改就是 None）。"""
    command = command.strip()
    if not command:
        return None
    match = re.match(r"(\d?[A-Za-z]+)(.*)", command, re.S)
    if not match:
        return None
    key = match.group(1).lower()
    rest = match.group(2).strip()
    if key in ("b", "i", "u"):
        state[{"b": "bold", "i": "italic", "u": "underline"}[key]] = (
            rest not in ("0", ""))
        return None
    if key == "an":
        align = _ass_align(rest)
        state["align"] = align
        return align
    if key in ("c", "1c", "3c", "4c"):
        colour = _ass_colour(rest)
        if colour:
            state["colour"] = colour
        return None
    return None


def _ass_inline(text: str, base: dict) -> tuple[str, int]:
    """ASS 行内文本 → 带内联标签的文本，并取出 \\anN 对齐。

    覆盖标签是"开关式"的（\\b1 开、\\b0 关），这里维护一份当前样式，
    按片段包标签：状态变了才先关旧的、再开新的，避免整段被多余的标签包住。
    """
    state = dict(base)
    align = int(base.get("align") or 0)
    pieces: list[str] = []
    opened: dict | None = None

    def flush(chunk: str) -> None:
        nonlocal opened
        if not chunk:
            return
        current = {k: state[k] for k in (*_ASS_STYLE_KEYS, "colour")}
        if opened is None:
            pieces.append(_open_tags(current) + chunk)
            opened = current
            return
        if opened == current:
            pieces.append(chunk)
            return
        pieces.append(_close_tags(opened) + _open_tags(current) + chunk)
        opened = current

    for token in re.split(r"(\{[^}]*\})", text):
        if not token:
            continue
        if token.startswith("{") and token.endswith("}"):
            flush("")
            for command in token[1:-1].split("\\")[1:]:
                changed = _apply_ass_command(command, state)
                if changed is not None:
                    align = changed
            # 关闭旧样式：下一次 flush 会重新开
            if opened is not None:
                pieces.append(_close_tags(opened))
                opened = None
        else:
            flush(token.replace("\\N", "\n").replace("\\n", "\n")
                  .replace("\\h", " "))
    if opened is not None:
        pieces.append(_close_tags(opened))
    return "".join(pieces), align


def _vtt_settings(align: int) -> str:
    if not 1 <= align <= 9:
        return ""
    return f" line:{_VTT_LINE[align]} align:{_VTT_ALIGN[align]}"


def _vtt_align_from_settings(settings: str) -> int:
    """VTT cue settings → ASS \anN（无位置信息时按底部居中）。"""
    horiz = {"start": 1, "left": 1, "center": 2, "middle": 2,
             "end": 3, "right": 3}
    match = re.search(r"align:([a-zA-Z]+)", settings)
    column = horiz.get(match.group(1).lower(), 2) if match else 2
    # VTT 没写 line 时默认在底部，和 ASS 的 1/2/3 一致
    row = 3
    line = re.search(r"line:(-?\d+(?:\.\d+)?)%", settings)
    if line:
        try:
            percent = float(line.group(1))
        except ValueError:
            percent = 100.0
        row = 1 if percent <= 25 else (2 if percent <= 75 else 3)
    # ASS 的行号是顶部 7-9、中部 4-6、底部 1-3，和 VTT 的上下顺序相反
    return (3 - row) * 3 + column


def _ass_from_tags(text: str, align: int) -> str:
    """内联标签 → ASS 覆盖标签；颜色转回 ASS 的 &HBBGGRR&。"""
    def colour(match: re.Match[str]) -> str:
        rgb = (match.group(1) or "").lstrip(".")
        if len(rgb) != 6:
            return ""
        return "{\\c&H" + (rgb[4:6] + rgb[2:4] + rgb[0:2]).upper() + "&}"

    text = re.sub(r"<c(\.[0-9a-fA-F]{6})>", colour, text)
    # 替换串里不能直接写 \c / \b（re 会当成非法转义），用函数返回字面量
    text = re.sub(r"</c>", lambda _m: "{\\c&HFFFFFF&}", text)
    text = re.sub(r"<b\b[^>]*>", lambda _m: "{\\b1}", text, flags=re.I)
    text = re.sub(r"</b>", lambda _m: "{\\b0}", text, flags=re.I)
    text = re.sub(r"<i\b[^>]*>", lambda _m: "{\\i1}", text, flags=re.I)
    text = re.sub(r"</i>", lambda _m: "{\\i0}", text, flags=re.I)
    text = re.sub(r"<u\b[^>]*>", lambda _m: "{\\u1}", text, flags=re.I)
    text = re.sub(r"</u>", lambda _m: "{\\u0}", text, flags=re.I)
    text = re.sub(r"<[^>]+>", "", text)
    prefix = f"{{\\an{align}}}" if 1 <= align <= 9 else ""
    return prefix + text.replace("\n", "\\N")


def _parse_time(raw: str) -> float:
    text = (raw or "").strip().replace(",", ".")
    match = _TIME_RE.match(text)
    if match:
        h, m, s, frac = match.groups()
    else:
        short = _SHORT_TIME_RE.match(text)
        if not short:
            raise _SubtitleProblem(f"无法识别的时间码：{raw!r}")
        h = "0"
        m, s, frac = short.groups()
    seconds = int(h) * 3600 + int(m) * 60 + int(s)
    if frac:
        seconds += int(frac.ljust(3, "0")[:3]) / 1000
    return float(seconds)


def _fmt_srt(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


def _fmt_vtt(seconds: float) -> str:
    return _fmt_srt(seconds).replace(",", ".")


def _fmt_ass(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    h, rem = divmod(cs, 360_000)
    m, rem = divmod(rem, 6_000)
    s, cs = divmod(rem, 100)
    return f"{h}:{m:02d}:{s:02d}.{cs:02d}"


def _fmt_ttml(seconds: float) -> str:
    return _fmt_srt(seconds).replace(",", ".")


def _fmt_sbv(seconds: float) -> str:
    ms = max(0, int(round(seconds * 1000)))
    h, rem = divmod(ms, 3_600_000)
    m, rem = divmod(rem, 60_000)
    s, ms = divmod(rem, 1000)
    return f"{h}:{m:02d}:{s:02d}.{ms:03d}"


def _fmt_lrc(seconds: float) -> str:
    cs = max(0, int(round(seconds * 100)))
    m, rem = divmod(cs, 6_000)
    s, cs = divmod(rem, 100)
    return f"{m:02d}:{s:02d}.{cs:02d}"


def _read_text(path: Path) -> str:
    data = path.read_bytes()
    # UTF-16 只在有 BOM 时尝试：无 BOM 的 GBK 文本按 utf-16 解会得到乱码
    encodings = ("utf-8-sig", "utf-16", "gb18030") if data[:2] in (
        b"\xff\xfe", b"\xfe\xff"
    ) else ("utf-8-sig", "gb18030")
    for encoding in encodings:
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def _clean_vtt_text(text: str) -> str:
    """去掉 VTT 的 cue 标签/时间戳，保留粗体斜体下划线与颜色类。

    颜色类（<c.rrggbb>）是 VTT 表达 ASS 颜色的方式，留着才能回写 ASS；
    其它标签（ruby、voice、lang 等）只会变成 SRT 里的字面垃圾，直接删。
    """
    text = re.sub(r"<(?!/?(?:i|b|u|c)\b)[^>]*>", "", text)
    return re.sub(r"\d{2}:\d{2}(?::\d{2})?\.\d{3}", "", text)


def _parse_srt(text: str) -> list[_Cue]:
    cues: list[_Cue] = []
    blocks = re.split(r"\n\s*\n", text.replace("\r\n", "\n").replace("\r", "\n"))
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n")]
        if not lines or not any(line.strip() for line in lines):
            continue
        timeline_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timeline_index is None:
            continue
        left, right = lines[timeline_index].split("-->", 1)
        start = _parse_time(left)
        end = _parse_time(right.strip().split()[0] if right.strip() else "")
        body = "\n".join(lines[timeline_index + 1:]).strip()
        if end <= start:
            raise _SubtitleProblem("字幕时间轴结束时间不大于开始时间")
        align = 0
        found = _SRT_AN_RE.search(body)
        if found:
            align = int(found.group(1))
            body = _SRT_AN_RE.sub("", body).strip()
        cues.append(_Cue(start, end, body, align))
    return cues


def _parse_vtt(text: str) -> list[_Cue]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    blocks = re.split(r"\n\s*\n", normalized)
    cues: list[_Cue] = []
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n")]
        if not lines:
            continue
        first = lines[0].strip().upper()
        if first.startswith("WEBVTT"):
            # 头块可能带 Kind/Language 等元数据，没有时间轴就跳过
            if not any("-->" in line for line in lines):
                continue
        if first in ("NOTE", "STYLE", "REGION") or first.startswith("NOTE "):
            continue
        timeline_index = next((i for i, line in enumerate(lines) if "-->" in line), None)
        if timeline_index is None:
            continue
        left, right = lines[timeline_index].split("-->", 1)
        tokens = right.strip().split() if right.strip() else []
        end_token = tokens[0] if tokens else ""
        start = _parse_time(left)
        end = _parse_time(end_token)
        body = "\n".join(lines[timeline_index + 1:]).strip()
        if end <= start:
            raise _SubtitleProblem("字幕时间轴结束时间不大于开始时间")
        align = _vtt_align_from_settings(" ".join(tokens[1:]))
        cues.append(_Cue(start, end, _clean_vtt_text(body).strip(), align))
    return cues


def _parse_ass(text: str) -> list[_Cue]:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    styles = _ass_styles(lines)
    in_events = False
    fields: list[str] = []
    cues: list[_Cue] = []
    for line in lines:
        stripped = line.strip()
        if stripped.lower() == "[events]":
            in_events = True
            continue
        if in_events and stripped.startswith("[") and stripped.endswith("]"):
            in_events = False
        if not in_events:
            continue
        if stripped.lower().startswith("format:"):
            fields = [part.strip() for part in stripped.split(":", 1)[1].split(",")]
            continue
        if not stripped.lower().startswith("dialogue:"):
            continue
        if not fields:
            raise _SubtitleProblem("ASS 的 [Events] 缺少 Format 行")
        values = stripped.split(":", 1)[1].split(",", len(fields) - 1)
        if len(values) < len(fields):
            values += [""] * (len(fields) - len(values))
        row = dict(zip(fields, values, strict=True))
        start = _parse_time(row.get("Start", ""))
        end = _parse_time(row.get("End", ""))
        # 整条字幕的基线样式来自 Style 行，行内覆盖标签再逐段叠加
        base = dict(_ASS_DEFAULT_STYLE)
        style_name = str(row.get("Style") or "").strip()
        if style_name and style_name in styles:
            base.update(styles[style_name])
        body, align = _ass_inline(str(row.get("Text") or ""), base)
        if end <= start:
            raise _SubtitleProblem("ASS 字幕结束时间不大于开始时间")
        cues.append(_Cue(start, end, body.strip(), align))
    return cues


def _ttml_time(raw: str) -> float:
    """TTML 时间：时钟值（hh:mm:ss.mmm）或偏移值（1.5s / 200ms / 2m）。"""
    text = (raw or "").strip()
    if not text:
        raise _SubtitleProblem("TTML 条目缺少 begin/end 时间")
    unit = re.fullmatch(r"([0-9]+(?:\.[0-9]+)?)(h|m|s|ms)", text, re.I)
    if unit:
        value, suffix = float(unit.group(1)), unit.group(2).lower()
        return value * {"h": 3600, "m": 60, "s": 1, "ms": 0.001}[suffix]
    return _parse_time(text)


def _ttml_text(el: ET.Element, index: dict[str, ET.Element] | None = None) -> str:
    parts: list[str] = []
    if el.text:
        parts.append(el.text)
    for child in el:
        local = child.tag.rsplit("}", 1)[-1].lower()
        if local == "br":
            parts.append("\n")
        else:
            inner = _ttml_text(child, index)
            style = _ttml_style_tags(child, index)
            if style and inner.strip():
                inner = style[0] + inner + style[1]
            parts.append(inner)
        if child.tail:
            parts.append(child.tail)
    return "".join(parts)


_TTML_STYLE_NS = "http://www.w3.org/ns/ttml#styling"

# TTML 的命名色：只收 CSS 基础 16 色，够覆盖 <span tts:color="red"> 这类写法；
# rgb()/rgba() 一律不猜，认不出就当没写颜色。
_TTML_NAMED_COLOURS = {
    "white": "#ffffff", "black": "#000000", "red": "#ff0000", "lime": "#00ff00",
    "green": "#008000", "blue": "#0000ff", "yellow": "#ffff00",
    "cyan": "#00ffff", "aqua": "#00ffff", "magenta": "#ff00ff",
    "fuchsia": "#ff00ff", "gray": "#808080", "grey": "#808080",
    "silver": "#c0c0c0", "maroon": "#800000", "navy": "#000080",
    "olive": "#808000", "purple": "#800080", "teal": "#008080",
}

# ASS 的 \an 编码：1-3 底、4-6 中、7-9 顶；每段里左中右
_TTML_TEXT_ALIGN = {1: "left", 2: "center", 3: "right", 4: "left",
                    5: "center", 6: "right", 7: "left", 8: "center", 9: "right"}
_TTML_DISPLAY_ALIGN = {1: "after", 2: "after", 3: "after", 4: "center",
                       5: "center", 6: "center", 7: "before", 8: "before",
                       9: "before"}


def _ttml_colour(raw: str) -> str:
    """TTML 颜色（#rgb / #rrggbb / 命名色）→ #rrggbb；白色当无色，认不出返回空。"""
    text = (raw or "").strip().lower()
    if not text:
        return ""
    if text in _TTML_NAMED_COLOURS:
        value = _TTML_NAMED_COLOURS[text]
    elif text.startswith("#"):
        digits = re.sub(r"[^0-9a-f]", "", text)
        if len(digits) == 3:
            digits = "".join(char * 2 for char in digits)
        if len(digits) != 6:
            return ""
        value = "#" + digits
    else:
        return ""      # rgb()/rgba()/currentColor 之类不猜
    return "" if value == "#ffffff" else value


def _ttml_local(key: str) -> tuple[str, str]:
    """TTML 属性名 → (命名空间, 本地名)。

    真实文件里属性名是 `{http://...}textAlign`；但也有人手写成 `tts:textAlign`
    （没声明命名空间，甚至不是合法 XML 却确实在流传），两种都归一。
    """
    if key.startswith("{"):
        space, local = key[1:].split("}", 1)
        return space, local
    if ":" in key:
        prefix, local = key.split(":", 1)
        # 已知前缀认为就是 styling 命名空间
        return (_TTML_STYLE_NS if prefix == "tts" else prefix), local
    return "", key


_XML_ID = "{http://www.w3.org/XML/1998/namespace}id"


def _ttml_id(el: ET.Element) -> str:
    for key in (_XML_ID, "id"):
        value = el.attrib.get(key)
        if value:
            return str(value).strip()
    return ""


def _ttml_index(root: ET.Element) -> dict[str, ET.Element]:
    """收集 <style> 与 <region> 定义，按 xml:id（也认裸 id）建索引。

    同 id 重复定义时保留第一个：TTML 规范里重复 id 是错误文件，
    这里不报错也不猜哪个"更对"，按文档顺序取先出现的那个。
    """
    out: dict[str, ET.Element] = {}
    for el in root.iter():
        local = el.tag.rsplit("}", 1)[-1].lower()
        if local not in ("style", "region"):
            continue
        ident = _ttml_id(el)
        if ident and ident not in out:
            out[ident] = el
    return out


def _ttml_effective(el: ET.Element, index: dict[str, ET.Element],
                    seen: set[int] | None = None) -> dict[str, str]:
    """把 style / region 引用折算成一层属性；元素自己的属性覆盖被引用的定义。

    规范允许 style 再引 style、region 引 style，所以递归展开；`seen` 记已展开的
    元素，挡住 a→b→a 这种环（真实文件里出现过，不挡会无限递归直接崩）。
    """
    seen = set() if seen is None else seen
    merged: dict[str, str] = {}
    for ref_key in ("style", "region"):
        raw = el.attrib.get(ref_key)
        if not raw:
            continue
        for ref in str(raw).split():
            target = index.get(ref)
            if target is None or id(target) in seen:
                continue
            seen.add(id(target))
            merged.update(_ttml_effective(target, index, seen))
    merged.update({key: str(value) for key, value in el.attrib.items()})
    return merged


def _ttml_style_tags(el: ET.Element,
                     index: dict[str, ET.Element] | None = None) -> tuple[str, str] | None:
    """把一个 TTML 元素（<p> 或 <span>）的 tts:* 样式转成内部 <b>/<i>/<u>/<c.xxxxxx>。

    `index` 是 <style>/<region> 定义表：带 `style="s1"` 或 `region="r1"` 的元素，
    先把被引用的定义折算进来，再让元素自己的属性覆盖——规范里这两者就是"默认值"。
    """
    attrib = el.attrib if index is None else _ttml_effective(el, index)
    state = {"bold": False, "italic": False, "underline": False, "colour": ""}
    for key, value in attrib.items():
        space, local = _ttml_local(key)
        if space and space != _TTML_STYLE_NS:
            continue   # 别的命名空间不是样式，别误读
        text = str(value).strip().lower()
        if local == "fontWeight":
            state["bold"] = text in ("bold", "bolder", "600", "700", "800", "900")
        elif local == "fontStyle":
            state["italic"] = text in ("italic", "oblique")
        elif local == "textDecoration":
            state["underline"] = "underline" in text
        elif local == "color":
            colour = _ttml_colour(text)
            if colour:
                state["colour"] = colour
    if not state["colour"] and not any(state[name] for name in _ASS_STYLE_KEYS):
        return None
    return _open_tags(state), _close_tags(state)


def _ttml_align(attrib: dict) -> int:
    """从 <p> 的 tts:textAlign / tts:displayAlign 推出 \\an1-9 编码。

    两个都没写时返回 0（交给各格式自己的默认位置），不凭空造一个位置出来。
    TTML 默认 displayAlign 是 before（顶部），但字幕的实际默认在底部，
    所以只写了 textAlign 时按底部推算——这是字幕场景里唯一不反常的选择。
    """
    horizontal = ""
    vertical = ""
    for key, value in attrib.items():
        _space, local = _ttml_local(key)
        if local == "textAlign":
            horizontal = str(value).strip().lower()
        elif local == "displayAlign":
            vertical = str(value).strip().lower()
    if not horizontal and not vertical:
        return 0
    base = {"after": 0, "center": 3, "before": 6}.get(vertical or "after", 0)
    offset = {"left": 1, "start": 1, "center": 2,
              "right": 3, "end": 3}.get(horizontal or "center", 2)
    return base + offset


def _parse_ttml(text: str) -> list[_Cue]:
    if "<!doctype" in text.lower() or "<!entity" in text.lower():
        raise _SubtitleProblem("TTML 含 DTD / 实体声明，出于安全考虑不解析")
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise _SubtitleProblem(f"TTML 解析失败：{exc}") from exc

    cues: list[_Cue] = []
    index = _ttml_index(root)
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1].lower() != "p":
            continue
        start = _ttml_time(el.attrib.get("begin", ""))
        if el.attrib.get("end"):
            end = _ttml_time(el.attrib["end"])
        elif el.attrib.get("dur"):
            end = start + _ttml_time(el.attrib["dur"])
        else:
            end = start + 4.0
        body = _ttml_text(el, index).strip()
        if not body:
            continue
        # <p tts:color="red">文字</p> 这种把样式挂在段落上的写法同样有效，
        # 内部表示没有"段落级样式"，就等价包一层内联标签
        own = _ttml_style_tags(el, index)
        if own:
            body = own[0] + body + own[1]
        if end <= start:
            raise _SubtitleProblem("TTML 字幕结束时间不大于开始时间")
        # 位置同样走 style/region 链：p 自己写的 textAlign 优先于 region 的设定
        cues.append(_Cue(start, end, body, _ttml_align(_ttml_effective(el, index))))
    return cues


_SBV_TIME_RE = re.compile(
    r"^\s*(\d{1,2}):(\d{1,2}):(\d{1,2})[.,](\d{1,3})\s*,\s*"
    r"(\d{1,2}):(\d{1,2}):(\d{1,2})[.,](\d{1,3})\s*$"
)


def _parse_sbv(text: str) -> list[_Cue]:
    normalized = text.replace("\r\n", "\n").replace("\r", "\n")
    cues: list[_Cue] = []
    blocks = re.split(r"\n\s*\n", normalized)
    for block in blocks:
        lines = [line.rstrip() for line in block.split("\n")]
        if not lines:
            continue
        match = _SBV_TIME_RE.match(lines[0])
        if not match:
            continue
        h1, m1, s1, f1, h2, m2, s2, f2 = match.groups()
        start = (int(h1) * 3600 + int(m1) * 60 + int(s1)
                 + int(f1.ljust(3, "0")[:3]) / 1000)
        end = (int(h2) * 3600 + int(m2) * 60 + int(s2)
               + int(f2.ljust(3, "0")[:3]) / 1000)
        body = "\n".join(lines[1:]).strip()
        if end <= start:
            raise _SubtitleProblem("SBV 字幕结束时间不大于开始时间")
        if body:
            cues.append(_Cue(start, end, body))
    return cues


_SYNC_RE = re.compile(r"<sync\b([^>]*)>", re.I)
_START_ATTR_RE = re.compile(r"\bstart\s*=\s*[\"']?(\d+)", re.I)
_END_ATTR_RE = re.compile(r"\bend\s*=\s*[\"']?(\d+)", re.I)


def _sami_plain(fragment: str) -> str:
    fragment = re.sub(r"<br\s*/?>", "\n", fragment, flags=re.I)
    fragment = re.sub(r"<[^>]+>", "", fragment)
    text = html.unescape(fragment).replace("\xa0", " ")
    return "\n".join(line.strip() for line in text.splitlines()).strip()


def _parse_sami(text: str) -> list[_Cue]:
    matches = list(_SYNC_RE.finditer(text))
    entries: list[tuple[float, float | None, str]] = []
    for index, match in enumerate(matches):
        start_raw = _START_ATTR_RE.search(match.group(1))
        if not start_raw:
            continue
        end_raw = _END_ATTR_RE.search(match.group(1))
        next_start = None
        if index + 1 < len(matches):
            next_raw = _START_ATTR_RE.search(matches[index + 1].group(1))
            if next_raw:
                next_start = int(next_raw.group(1)) / 1000
        body_start = match.end()
        body_end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = _sami_plain(text[body_start:body_end])
        end = int(end_raw.group(1)) / 1000 if end_raw else next_start
        entries.append((int(start_raw.group(1)) / 1000, end, body))

    cues: list[_Cue] = []
    for start, end, body in entries:
        if not body:
            continue
        if end is None:
            end = start + 4.0
        if end <= start:
            end = start + 4.0
        cues.append(_Cue(start, end, body))
    return cues


_LRC_TAG_RE = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")
_LRC_OFFSET_RE = re.compile(r"^\[offset:([+-]?\d+)\]$", re.I)


def _parse_lrc(text: str) -> list[_Cue]:
    offset = 0.0
    rows: list[tuple[float, str]] = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        stripped = line.strip()
        offset_match = _LRC_OFFSET_RE.match(stripped)
        if offset_match:
            offset = int(offset_match.group(1)) / 1000
            continue
        tags = list(_LRC_TAG_RE.finditer(stripped))
        if not tags:
            continue
        body = stripped[tags[-1].end():].strip()
        if not body:
            continue
        for tag in tags:
            m, s, frac = tag.groups()
            seconds = int(m) * 60 + int(s)
            if frac:
                seconds += int(frac.ljust(3, "0")[:3]) / 1000
            rows.append((max(0.0, seconds + offset), body))

    rows.sort(key=lambda item: item[0])
    cues: list[_Cue] = []
    for index, (start, body) in enumerate(rows):
        end = rows[index + 1][0] if index + 1 < len(rows) else start + 4.0
        if end <= start:
            end = start + 4.0
        cues.append(_Cue(start, end, body))
    return cues


def _render_srt(cues: list[_Cue]) -> str:
    """SRT：保留 b/i/u，颜色剥掉（SRT 没有颜色表达），位置用 {\anN}。

    {\anN} 是 Aegisub / ffmpeg / VLC 都认的事实标准写法；位置为底部居中
    （ASS 的 2）时不写，避免给普通字幕添无意义的覆盖标签。
    """
    parts = []
    for index, cue in enumerate(cues, start=1):
        body = _SRT_COLOUR_RE.sub("", cue.text)
        if 1 <= cue.align <= 9 and cue.align != 2:
            body = f"{{\\an{cue.align}}}" + body
        parts.append(f"{index}\n{_fmt_srt(cue.start)} --> {_fmt_srt(cue.end)}\n{body}")
    return "\n\n".join(parts) + "\n"


def _render_vtt(cues: list[_Cue]) -> str:
    """VTT：颜色用 <c.rrggbb> 类 + STYLE 块着色，位置用 cue settings。"""
    colours: list[str] = []
    for cue in cues:
        for match in re.finditer(r"<c\.([0-9a-fA-F]{6})>", cue.text):
            value = match.group(1).lower()
            if value not in colours:
                colours.append(value)
    parts = ["WEBVTT"]
    if colours:
        style = ["STYLE", ""]
        for value in colours:
            style.append(f"::cue(.{value}) {{ color: #{value}; }}")
        parts.append("\n".join(style))
    for cue in cues:
        settings = _vtt_settings(cue.align) if cue.align != 2 else ""
        parts.append(f"{_fmt_vtt(cue.start)} --> {_fmt_vtt(cue.end)}{settings}"
                     f"\n{cue.text}")
    return "\n\n".join(parts) + "\n"


_ASS_HEADER = """[Script Info]
ScriptType: v4.00+
PlayResX: 1920
PlayResY: 1080
WrapStyle: 0
ScaledBorderAndShadow: yes

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,48,&H00FFFFFF,&H000000FF,&H00000000,&H00000000,0,0,0,0,100,100,0,0,1,2,1,2,10,10,10,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""


def _render_ass(cues: list[_Cue]) -> str:
    """ASS：b/i/u、颜色、位置都写回覆盖标签，不再一律压成纯文本。"""
    rows = []
    for cue in cues:
        body = _ass_from_tags(cue.text, cue.align)
        rows.append(
            f"Dialogue: 0,{_fmt_ass(cue.start)},{_fmt_ass(cue.end)},"
            f"Default,,0,0,0,,{body}"
        )
    return _ASS_HEADER + "\n".join(rows) + "\n"


_TTML_INNER_TAG_RE = re.compile(r"<(/?)(b|i|u|c(?:\.([0-9a-fA-F]{6}))?)>")


def _ttml_from_tags(text: str) -> str:
    """内部标签（<b>/<i>/<u>/<c.rrggbb>）→ TTML <span tts:*>，纯文本照常转义。"""
    out: list[str] = []
    depth = 0
    pos = 0
    for match in _TTML_INNER_TAG_RE.finditer(text):
        chunk = text[pos:match.start()]
        if chunk:
            out.append(html.escape(chunk, quote=False))
        pos = match.end()
        closing, tag = match.group(1), match.group(2)
        if closing:
            if depth:
                out.append("</span>")
                depth -= 1
            continue
        if tag.startswith("c"):
            colour = (match.group(3) or "").lower()
            attrs = f' tts:color="#{colour}"' if colour else ""
        elif tag == "b":
            attrs = ' tts:fontWeight="bold"'
        elif tag == "i":
            attrs = ' tts:fontStyle="italic"'
        else:
            attrs = ' tts:textDecoration="underline"'
        out.append(f"<span{attrs}>")
        depth += 1
    tail = text[pos:]
    if tail:
        out.append(html.escape(tail, quote=False))
    out.extend("</span>" for _ in range(depth))   # 补齐没闭合的标签
    return "".join(out)


def _ttml_layout(align: int) -> str:
    """位置 → <p> 上的 tts:textAlign / tts:displayAlign；底部居中不写。"""
    if align not in _TTML_TEXT_ALIGN or align == 2:
        return ""
    return (f' tts:textAlign="{_TTML_TEXT_ALIGN[align]}"'
            f' tts:displayAlign="{_TTML_DISPLAY_ALIGN[align]}"')


def _render_ttml(cues: list[_Cue]) -> str:
    body = []
    for cue in cues:
        text = _ttml_from_tags(cue.text).replace("\n", "<br/>")
        body.append(
            f'      <p begin="{_fmt_ttml(cue.start)}" '
            f'end="{_fmt_ttml(cue.end)}"{_ttml_layout(cue.align)}>{text}</p>'
        )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<tt xmlns="http://www.w3.org/ns/ttml" '
        'xmlns:tts="http://www.w3.org/ns/ttml#styling" xml:lang="zh">\n'
        "  <body>\n    <div>\n" + "\n".join(body) + "\n"
        "    </div>\n  </body>\n</tt>\n"
    )


def _render_sbv(cues: list[_Cue]) -> str:
    parts = []
    for cue in cues:
        parts.append(
            f"{_fmt_sbv(cue.start)},{_fmt_sbv(cue.end)}\n{cue.text}"
        )
    return "\n\n".join(parts) + "\n"


def _render_sami(cues: list[_Cue]) -> str:
    parts = [
        "<SAMI>",
        "<HEAD><TITLE>万象字幕</TITLE></HEAD>",
        "<BODY>",
    ]
    for cue in cues:
        text = html.escape(cue.text).replace("\n", "<br>")
        parts.append(f'<SYNC Start="{int(round(cue.start * 1000))}">'
                     f'<P Class="CC">{text}')
        parts.append(f'<SYNC Start="{int(round(cue.end * 1000))}">'
                     '<P Class="CC">&nbsp;')
    parts.append("</BODY>")
    parts.append("</SAMI>")
    return "\n".join(parts) + "\n"


def _render_lrc(cues: list[_Cue]) -> str:
    lines = []
    for cue in cues:
        text = " ".join(line.strip() for line in cue.text.splitlines() if line.strip())
        lines.append(f"[{_fmt_lrc(cue.start)}]{text}")
    return "\n".join(lines) + "\n"


class SubtitleEngine:
    """字幕引擎：解析 → 统一 Cue → 按目标格式输出。"""

    def available(self) -> bool:
        return True

    def run(self, job: Job, preset: dict, output: object) -> Result:
        src = Path(job.primary_source)
        target = job.target_format.ext.lower()
        try:
            raw = _read_text(src)
            source_ext = (preset.get("src_ext") or src.suffix.lstrip(".")).lower()
            if source_ext == "srt":
                cues = _parse_srt(raw)
            elif source_ext == "vtt":
                cues = _parse_vtt(raw)
            elif source_ext in ("ass", "ssa"):
                cues = _parse_ass(raw)
            elif source_ext in ("ttml", "dfxp"):
                cues = _parse_ttml(raw)
            elif source_ext == "sbv":
                cues = _parse_sbv(raw)
            elif source_ext in ("sami", "smi"):
                cues = _parse_sami(raw)
            elif source_ext == "lrc":
                cues = _parse_lrc(raw)
            else:
                # 扩展名不可信时按内容嗅探，避免 .txt 改名后直接拒绝
                head = raw.lstrip()
                if head.upper().startswith("WEBVTT"):
                    cues = _parse_vtt(raw)
                elif "[SCRIPT INFO]" in raw.upper():
                    cues = _parse_ass(raw)
                elif head.startswith("<") and "<tt" in raw[:500].lower():
                    cues = _parse_ttml(raw)
                elif head.upper().startswith("<SAMI"):
                    cues = _parse_sami(raw)
                elif _LRC_TAG_RE.search(raw[:500]):
                    cues = _parse_lrc(raw)
                else:
                    cues = _parse_srt(raw)
            if not cues:
                return Result.failure("没有解析到任何字幕条目，请检查文件内容。")
            if target == "srt":
                rendered = _render_srt(cues)
            elif target == "vtt":
                rendered = _render_vtt(cues)
            elif target == "ass":
                rendered = _render_ass(cues)
            elif target in ("ttml", "dfxp"):
                rendered = _render_ttml(cues)
            elif target == "sbv":
                rendered = _render_sbv(cues)
            elif target in ("sami", "smi"):
                rendered = _render_sami(cues)
            elif target == "lrc":
                rendered = _render_lrc(cues)
            else:
                return Result.failure(f"不支持的字幕目标格式：{target}")

            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(rendered, encoding="utf-8")
            job.progress = 1.0
            return Result.success(output)
        except _SubtitleProblem as exc:
            return Result.failure(f"字幕解析失败：{exc}")
        except OSError as exc:
            return Result.failure(f"字幕文件读取/写入失败：{exc}")
        except Exception as exc:
            return Result.failure(f"字幕转换失败：{type(exc).__name__}: {exc}")
