"""docx 目录域（TOC）重建。

背景（实测结论，见 .runtime/probe_toc.py）：

* LibreOffice 无头 ``--convert-to pdf`` 会刷新 **字段**（REF / PAGE / NUMPAGES），
  所以交叉引用在 PDF 里是准的；
* 但它 **不刷新目录索引**：TOC 域没有缓存结果时，PDF 的目录区整块空白；
  有缓存结果时，原样印出 Word 里那串过期页码。两种情况用户都不能用。

于是这里自己补：先按标题层次收集目录条目，再把 TOC 域整块换成
「缩进 + 标题 + 点线制表位 + 页码」的静态目录（标题本来有书签的再加内链，
PDF 里可点击跳转）。页码只有排版后才知道，所以做成迭代：转换 → 抽文本找标题页
→ 回填 → 再转换；目录行数固定后页码即收敛，通常两轮到位，最多三轮。

所有改写只发生在临时副本上，不动用户原文件。改写走 **字符串手术** 而不是
ElementTree 重序列化：后者会把 ``w:``/``r:`` 等前缀改成 ``ns0:``，Word 与
LibreOffice 虽多能容错，但没有必要冒这个险。
"""
from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from xml.etree import ElementTree as ET

W_NS = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
_W = f"{{{W_NS}}}"
_DOC = "word/document.xml"
_STYLES = "word/styles.xml"

_TOC_LEVELS_RE = re.compile(r'\\o\s+"?(\d+)-(\d+)"?')
_TOC_INSTR_RE = re.compile(r"^\s*TOC\b", re.IGNORECASE)
_HEADING_STYLE_RE = re.compile(r"^(?:heading|标题)\s*([1-9])$", re.IGNORECASE)
_PARA_RE = re.compile(r"<w:p(?:\s[^>]*)?>.*?</w:p>|<w:p(?:\s[^>]*)?/>", re.S)
_FLD_CHAR_RE = re.compile(r'<w:fldChar[^>]*w:fldCharType="(begin|end|separate)"[^>]*/>')
_INSTR_RE = re.compile(r"<w:instrText[^>]*>(.*?)</w:instrText>", re.S)
_TEXT_RE = re.compile(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", re.S)
_TAB_POS = 9350        # A4 默认版心宽度（twips），点线制表位贴右边距
_INDENT_STEP = 420     # 每级缩进 0.74cm
# 目录自己的标题（"目　录""目录""Contents"）即使套了标题样式也不该收进目录
_TOC_TITLE_WORDS = {"目录", "contents", "tableofcontents"}


@dataclass
class Heading:
    """一个目录条目：层级、文字、书签名（可能为空）。"""

    level: int
    text: str
    bookmark: str = ""


@dataclass
class TocSpec:
    """文档里的首个 TOC 域：指令、级别范围、字符区间 [start, end)。"""

    instr: str = ""
    min_level: int = 1
    max_level: int = 3
    start: int = -1
    end: int = -1
    has_cache: bool = False

    @property
    def found(self) -> bool:
        return self.start >= 0 and self.end > self.start


@dataclass
class TocPlan:
    """扫描结论：域信息 + 标题清单。"""

    spec: TocSpec = field(default_factory=TocSpec)
    headings: list[Heading] = field(default_factory=list)


def _unescape(text: str) -> str:
    return (text.replace("&lt;", "<").replace("&gt;", ">")
            .replace("&quot;", '"').replace("&apos;", "'")
            .replace("&amp;", "&"))


def _escape(text: str) -> str:
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def read_document_xml(src: Path) -> str:
    with zipfile.ZipFile(src) as zf:
        if _DOC not in zf.namelist():
            raise ValueError("不是有效的 docx：缺少 word/document.xml")
        return zf.read(_DOC).decode("utf-8", "replace")


def _style_outline(styles: str | None) -> dict[str, int]:
    """样式 id → 大纲级别（0 起）。只认段落样式里的 outlineLvl。"""
    result: dict[str, int] = {}
    if not styles:
        return result
    try:
        root = ET.fromstring(styles)
    except ET.ParseError:
        return result
    for style in root.iter(_qn("style")):
        sid = style.get(_qn("styleId"))
        if not sid:
            continue
        for el in style.iter(_qn("outlineLvl")):
            raw = el.get(_qn("val"))
            if raw is not None and raw.isdigit():
                result[sid] = int(raw)
                break
    return result


def _qn(tag: str) -> str:
    return f"{_W}{tag}"


def _read_styles(src: Path) -> dict[str, int]:
    with zipfile.ZipFile(src) as zf:
        if _STYLES not in zf.namelist():
            return {}
        raw = zf.read(_STYLES).decode("utf-8", "replace")
    return _style_outline(raw)


def _find_toc_span(xml: str) -> TocSpec:
    """定位首个 TOC 域的字符区间，含它所在的整个段落。

    Word 生成的目录域形如：``<w:p>`` 里 ``fldChar begin`` + ``instrText``
    + ``separate``，随后若干目录段落，最后一段里 ``fldChar end``。也可能
    begin/end 都在同一段，或者整块用 ``w:fldSimple``。
    """
    simple = re.search(r'<w:fldSimple[^>]*w:instr="[^"]*\bTOC\b[^"]*"[^>]*>.*?</w:fldSimple>',
                       xml, re.S)
    if simple:
        spec = TocSpec(instr=_simple_instr(simple.group(0)))
        spec.start = _para_start(xml, simple.start())
        spec.end = _para_end(xml, simple.end())
        _apply_levels(spec)
        spec.has_cache = bool(_TEXT_RE.search(simple.group(0)))
        return spec

    depth = 0
    begin_at = -1
    begin_instr = ""
    for m in _FLD_CHAR_RE.finditer(xml):
        kind = m.group(1)
        if kind == "begin":
            if depth == 0 and begin_at < 0:
                # 看这一段里有没有 TOC 指令
                seg_end = xml.find("</w:p>", m.end())
                seg = xml[m.start():seg_end if seg_end > 0 else len(xml)]
                instr = "".join(_INSTR_RE.findall(seg))
                if _TOC_INSTR_RE.match(_unescape(instr).strip()):
                    begin_at = m.start()
                    begin_instr = _unescape(instr).strip()
                    depth = 1
                    continue
            if begin_at >= 0:
                depth += 1
        elif kind == "end" and begin_at >= 0:
            depth -= 1
            if depth == 0:
                spec = TocSpec(instr=begin_instr)
                spec.start = _para_start(xml, begin_at)
                spec.end = _para_end(xml, m.end())
                _apply_levels(spec)
                body = xml[spec.start:spec.end]
                sep = body.find('w:fldCharType="separate"')
                # 有缓存 = separate 之后出现过非空文字；空 <w:t></w:t> 不算
                spec.has_cache = bool(
                    sep >= 0 and any(t.strip() for t in _TEXT_RE.findall(body[sep:])))
                return spec
    return TocSpec()


def _simple_instr(block: str) -> str:
    m = re.search(r'w:instr="([^"]*)"', block)
    return _unescape(m.group(1)).strip() if m else ""


def _apply_levels(spec: TocSpec) -> None:
    m = _TOC_LEVELS_RE.search(spec.instr)
    if m:
        spec.min_level = max(1, int(m.group(1)))
        spec.max_level = max(spec.min_level, int(m.group(2)))


def _para_start(xml: str, pos: int) -> int:
    start = xml.rfind("<w:p", 0, pos)
    return start if start >= 0 else pos


def _para_end(xml: str, pos: int) -> int:
    end = xml.find("</w:p>", pos)
    return end + len("</w:p>") if end >= 0 else pos


def _para_level(seg: str, outline: dict[str, int]) -> int | None:
    ppr = re.search(r"<w:pPr>.*?</w:pPr>", seg, re.S)
    if not ppr:
        return None
    block = ppr.group(0)
    m = re.search(r'<w:pStyle[^>]*w:val="([^"]*)"', block)
    if m:
        sid = m.group(1)
        hm = _HEADING_STYLE_RE.match(sid)
        if hm:
            return int(hm.group(1))
        if sid in outline:
            return outline[sid] + 1
    m = re.search(r'<w:outlineLvl[^>]*w:val="(\d)"', block)
    if m:
        return int(m.group(1)) + 1
    return None


def _para_text(seg: str) -> str:
    return _unescape("".join(_TEXT_RE.findall(seg))).strip()


def _para_bookmark(seg: str) -> str:
    for m in re.finditer(r'<w:bookmarkStart[^>]*w:name="([^"]*)"', seg):
        name = m.group(1)
        if name and not name.startswith("_"):
            return name
    return ""


def _collect_headings(xml: str, spec: TocSpec,
                      outline: dict[str, int]) -> list[Heading]:
    headings: list[Heading] = []
    for m in _PARA_RE.finditer(xml):
        if spec.found and spec.start <= m.start() < spec.end:
            continue
        seg = m.group(0)
        level = _para_level(seg, outline)
        if level is None or level < spec.min_level or level > spec.max_level:
            continue
        text = _para_text(seg)
        if not text:
            continue
        if re.sub(r"\s+", "", text).lower() in _TOC_TITLE_WORDS:
            continue              # "目　录" 这类标题不自我收录
        headings.append(Heading(level=level, text=text,
                                bookmark=_para_bookmark(seg)))
    return headings


def plan(src: Path) -> TocPlan:
    """扫描：有没有目录域、域内级别范围、有多少可入目录的标题。"""
    xml = read_document_xml(src)
    spec = _find_toc_span(xml)
    if not spec.found:
        return TocPlan(spec=TocSpec(), headings=[])
    return TocPlan(spec=spec, headings=_collect_headings(xml, spec, _read_styles(src)))


def _entry_xml(heading: Heading, page: int) -> str:
    indent = max(0, heading.level - 1) * _INDENT_STEP
    body = (
        f'<w:r><w:t xml:space="preserve">{_escape(heading.text)}</w:t></w:r>'
        f'<w:r><w:tab/></w:r>'
        f'<w:r><w:t>{page}</w:t></w:r>'
    )
    if heading.bookmark:
        body = (f'<w:hyperlink w:anchor="{_escape(heading.bookmark)}" w:history="1">'
                f'{body}</w:hyperlink>')
    return (
        '<w:p><w:pPr>'
        '<w:pStyle w:val="TOC1"/>'
        f'<w:tabs><w:tab w:val="right" w:leader="dot" w:pos="{_TAB_POS}"/></w:tabs>'
        f'<w:ind w:left="{indent}" w:firstLine="0"/>'
        '<w:spacing w:before="0" w:after="0"/>'
        '</w:pPr>'
        f'{body}'
        '</w:p>'
    )


def render_entries(headings: list[Heading], pages: list[int]) -> str:
    return "".join(_entry_xml(h, p) for h, p in zip(headings, pages, strict=False))


def write_with_entries(src: Path, dst: Path, spec: TocSpec,
                       headings: list[Heading], pages: list[int]) -> None:
    """把 TOC 域区间换成静态目录，其余部件按原字节写出。"""
    with zipfile.ZipFile(src) as zin, zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zout:
        for item in zin.infolist():
            data = zin.read(item.filename)
            if item.filename == _DOC:
                xml = data.decode("utf-8", "replace")
                if spec.found:
                    current = _find_toc_span(xml)
                    # 区间以本次读到的 XML 为准，避免调用方传旧偏移
                    start, end = (current.start, current.end) if current.found else (
                        spec.start, spec.end)
                    xml = xml[:start] + render_entries(headings, pages) + xml[end:]
                data = xml.encode("utf-8")
            zout.writestr(item, data)


_DOT_LEADER_RE = re.compile(r"(?:\.{6,}|。{6,}|…{3,})")


def locate_pages(pdf: Path, headings: list[Heading]) -> list[int]:
    """在各页文本里按顺序找每个标题首次出现的页码（1 起）。

    两个坑要绕开：

    * **目录页自己印着所有标题**。不排除它，每个标题都会命中第 1 页、页码全错。
      目录行的点线制表位会被渲染成一长串点，所以「含六个以上连续点」的页判为
      目录页，不参与定位。
    * **标题在正文里也可能重复出现**，因此按顺序单调推进：第 i 个标题只在第
      i-1 个标题所在页及之后找。
    """
    try:
        import fitz
    except ImportError:              # pragma: no cover - 项目依赖里已有
        import pymupdf as fitz

    with fitz.open(str(pdf)) as doc:
        texts = [re.sub(r"\s+", "", page.get_text()) for page in doc]
    skip = {idx for idx, text in enumerate(texts) if _DOT_LEADER_RE.search(text)}
    result: list[int] = []
    cursor = 0
    for heading in headings:
        needle = re.sub(r"\s+", "", heading.text)
        found = 0
        if needle:
            for idx in range(cursor, len(texts)):
                if idx in skip:
                    continue
                if needle in texts[idx]:
                    found = idx + 1
                    cursor = idx
                    break
        result.append(found or min(cursor + 1, max(len(texts), 1)))
    return result


def normalize_toc_xml(xml: str) -> str:
    """去掉目录域里的旧缓存文字（缓存内容常常带错误页码，留着只会误导）。"""
    spec = _find_toc_span(xml)
    if not spec.found:
        return xml
    return xml[:spec.start] + xml[spec.end:]

