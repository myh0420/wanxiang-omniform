"""产物在线预览：把输出目录里的文件变成能在浏览器（尤其手机）里直接看的东西。

设计约束（和「本地运行·不上传」一致）：
- 只读、只认调用方已经校验过的产物路径；本模块不解析任何用户输入的名字。
- PDF 按需渲染单页，不整本转图；渲染结果进一个有界内存缓存，避免翻页重复计算。
- 文本类只读前 N 字节，超长直接标 truncated，绝不把 500MB 日志读进内存。
- Markdown 自己做最小渲染，全程先 html.escape 再拼标签，不给产物里的 HTML 任何执行机会。

对外只有四个函数：kind_of / pdf_pages / render_pdf_page / read_text / render_markdown。
"""

from __future__ import annotations

import hashlib
import html
import re
import threading
from pathlib import Path

# 能直接给 <img> 的图片（浏览器原生支持，含打包版里常见的几种）
IMAGE_EXTS = {
    ".png", ".jpg", ".jpeg", ".jfif", ".webp", ".bmp", ".gif",
    ".tif", ".tiff", ".ico", ".avif",
}
PDF_EXTS = {".pdf"}
TEXT_EXTS = {
    ".txt", ".text", ".log", ".md", ".markdown", ".mdown",
    ".csv", ".tsv", ".json", ".jsonl", ".ndjson", ".xml", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".properties", ".env",
    ".srt", ".vtt", ".ass", ".ssa", ".lrc", ".ttml", ".sbv", ".sami",
    ".ics", ".vcf", ".sql", ".diff", ".patch",
    ".py", ".js", ".ts", ".css", ".sh", ".bat", ".ps1",
    ".html", ".htm", ".xhtml",
}
MARKDOWN_EXTS = {".md", ".markdown", ".mdown"}
AUDIO_EXTS = {
    ".mp3", ".wav", ".m4a", ".aac", ".flac", ".ogg", ".oga", ".opus", ".wma", ".aiff",
}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".ogv", ".mkv"}

MIME_BY_EXT = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".jfif": "image/jpeg", ".webp": "image/webp", ".bmp": "image/bmp",
    ".gif": "image/gif", ".tif": "image/tiff", ".tiff": "image/tiff",
    ".ico": "image/x-icon", ".avif": "image/avif",
    ".pdf": "application/pdf",
    ".mp3": "audio/mpeg", ".wav": "audio/wav", ".m4a": "audio/mp4",
    ".aac": "audio/aac", ".flac": "audio/flac", ".ogg": "audio/ogg",
    ".oga": "audio/ogg", ".opus": "audio/ogg", ".wma": "audio/x-ms-wma",
    ".aiff": "audio/aiff",
    ".mp4": "video/mp4", ".webm": "video/webm", ".mov": "video/quicktime",
    ".m4v": "video/mp4", ".ogv": "video/ogg", ".mkv": "video/x-matroska",
}

TEXT_BYTES_LIMIT = 512 * 1024
TEXT_MAX_CHARS = 200_000
CACHE_PAGES = 8

_cache: dict[str, bytes] = {}
_cache_order: list[str] = []
_cache_lock = threading.Lock()


def kind_of(path: Path) -> str:
    """产物属于哪一类预览：pdf / image / text / markdown / audio / video / none。"""
    ext = path.suffix.lower()
    if ext in PDF_EXTS:
        return "pdf"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in MARKDOWN_EXTS:
        return "markdown"
    if ext in TEXT_EXTS:
        return "text"
    if ext in AUDIO_EXTS:
        return "audio"
    if ext in VIDEO_EXTS:
        return "video"
    return "none"


def mime_of(path: Path) -> str:
    return MIME_BY_EXT.get(path.suffix.lower(), "application/octet-stream")


def pdf_pages(path: Path) -> int:
    """PDF 页数；打不开就返回 0（由调用方转成「无法预览」而不是 500）。"""
    try:
        import fitz  # PyMuPDF，项目里本来就是必需依赖
    except Exception:
        return 0
    try:
        with fitz.open(path) as doc:
            return int(doc.page_count)
    except Exception:
        return 0


def _remember(key: str, data: bytes) -> None:
    with _cache_lock:
        _cache[key] = data
        _cache_order.append(key)
        while len(_cache_order) > CACHE_PAGES:
            old = _cache_order.pop(0)
            _cache.pop(old, None)


def _recall(key: str) -> bytes | None:
    with _cache_lock:
        return _cache.get(key)


def render_pdf_page(path: Path, page: int, width: int = 1240,
                    quality: int = 82) -> tuple[bytes, str]:
    """把 PDF 的第 page 页（1 基）渲染成 JPEG。返回 (bytes, mime)。

    宽度按手机屏实际像素给（前端传屏幕宽 × 2，上限 2000），既清楚又不至于
    让一张 A4 变成 8MB 的 PNG。页数越界抛 IndexError，打不开抛 ValueError。
    """
    try:
        import fitz
    except Exception as exc:  # pragma: no cover - 打包版一定有
        raise ValueError("pyMuPDF missing") from exc
    width = max(320, min(2000, int(width)))
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError("file gone") from exc
    key = hashlib.sha1(
        f"{path}|{stat.st_mtime_ns}|{stat.st_size}|{page}|{width}".encode()
    ).hexdigest()
    cached = _recall(key)
    if cached is not None:
        return cached, "image/jpeg"

    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise ValueError("cannot open pdf") from exc
    with doc:
        if page < 1 or page > doc.page_count:
            raise IndexError(f"page {page} out of 1..{doc.page_count}")
        # 先按目标宽度算缩放，再夹一层安全范围：极小页面别被放大到模糊
        rect = doc[page - 1].rect
        zoom = width / max(1.0, rect.width)
        zoom = max(0.2, min(4.0, zoom))
        pix = doc[page - 1].get_pixmap(matrix=fitz.Matrix(zoom, zoom), alpha=False)
        data = pix.tobytes("jpeg", jpg_quality=max(50, min(95, quality)))
    _remember(key, data)
    return data, "image/jpeg"


def read_text(path: Path) -> tuple[str, bool]:
    """读取文本产物的前一段。返回 (文本, 是否被截断)。

    编码按 UTF-8 → UTF-8-BOM → GB18030 依次试：老工具产出的 CSV/日志常见 GBK，
    直接当 UTF-8 读会整篇变成替换字符。
    """
    size = path.stat().st_size
    with open(path, "rb") as fh:
        raw = fh.read(TEXT_BYTES_LIMIT)
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    if not text:
        # 三种都失败（例如二进制混进 txt）：按 latin-1 兜底，至少不是空白
        text = raw.decode("latin-1", errors="replace")
    truncated = size > len(raw) or len(text) > TEXT_MAX_CHARS
    if len(text) > TEXT_MAX_CHARS:
        text = text[:TEXT_MAX_CHARS]
    # 统一换行，前端 <pre> 才不会出现半个 \r
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return text, truncated


_INLINE_CODE = re.compile(r"`([^`]+)`")
_BOLD = re.compile(r"\*\*([^*]+)\*\*|__([^_]+)__")
_ITALIC = re.compile(r"(?<![\w*])\*([^*\n]+)\*(?![\w*])")
_LINK = re.compile(r"\[([^\]]+)\]\((https?://[^\s)]+)\)")
_HEADING = re.compile(r"^(#{1,6})\s+(.*)$")
_ULIST = re.compile(r"^\s*[-*+]\s+(.*)$")
_OLIST = re.compile(r"^\s*(\d+)[.)]\s+(.*)$")
_FENCE = re.compile(r"^\s*```([\w+-]*)\s*$")
_RULE = re.compile(r"^\s*([-*_])\s*(\1\s*){2,}$")
_QUOTE = re.compile(r"^\s*>\s?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)+\|?\s*$")


def _inline(text: str) -> str:
    """行内语法：入参必须是已经 escape 过的文本，这里只加标签。"""
    out = _INLINE_CODE.sub(lambda m: f"<code>{m.group(1)}</code>", text)
    out = _BOLD.sub(lambda m: f"<strong>{m.group(1) or m.group(2)}</strong>", out)
    out = _ITALIC.sub(lambda m: f"<em>{m.group(1)}</em>", out)
    out = _LINK.sub(
        lambda m: f'<a href="{m.group(2)}" target="_blank" rel="noopener noreferrer">{m.group(1)}</a>',
        out,
    )
    return out


def _split_row(line: str) -> list[str]:
    body = line.strip()
    if body.startswith("|"):
        body = body[1:]
    if body.endswith("|"):
        body = body[:-1]
    return [cell.strip() for cell in body.split("|")]


def render_markdown(text: str) -> str:
    """最小 Markdown 渲染：标题/列表/引用/代码块/表格/分隔线/行内样式。

    刻意不做的：内嵌 HTML 原样透传（会被 escape 成文本）、图片外链（手机离线
    时是裂图，不如给链接）。产物里的任何标签都当字符处理，不存在 XSS 面。
    """
    lines = text.split("\n")
    out: list[str] = []
    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if _FENCE.match(line):
            lang = _FENCE.match(line).group(1)  # type: ignore[union-attr]
            i += 1
            buf: list[str] = []
            while i < n and not _FENCE.match(lines[i]):
                buf.append(lines[i])
                i += 1
            i += 1  # 跳过收尾的 ```
            code = html.escape("\n".join(buf))
            cls = f' class="lang-{html.escape(lang)}"' if lang else ""
            out.append(f"<pre class=\"md-code\"><code{cls}>{code}</code></pre>")
            continue
        if not line.strip():
            i += 1
            continue
        m = _HEADING.match(line)
        if m:
            level = len(m.group(1))
            out.append(f"<h{level}>{_inline(html.escape(m.group(2).strip()))}</h{level}>")
            i += 1
            continue
        if _RULE.match(line):
            out.append("<hr>")
            i += 1
            continue
        # 表格：当前行含 | 且下一行是分隔行
        if "|" in line and i + 1 < n and _TABLE_SEP.match(lines[i + 1]):
            header = _split_row(line)
            i += 2
            rows: list[list[str]] = []
            while i < n and "|" in lines[i] and lines[i].strip():
                rows.append(_split_row(lines[i]))
                i += 1
            head = "".join(f"<th>{_inline(html.escape(c))}</th>" for c in header)
            body = "".join(
                "<tr>" + "".join(f"<td>{_inline(html.escape(c))}</td>" for c in row) + "</tr>"
                for row in rows
            )
            out.append(f"<table class=\"md-table\"><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>")
            continue
        if _QUOTE.match(line):
            buf = []
            while i < n and _QUOTE.match(lines[i]):
                buf.append(_QUOTE.match(lines[i]).group(1))  # type: ignore[union-attr]
                i += 1
            out.append(
                "<blockquote>" + _inline(html.escape(" ".join(buf))) + "</blockquote>"
            )
            continue
        if _ULIST.match(line):
            buf = []
            while i < n and _ULIST.match(lines[i]):
                buf.append(_ULIST.match(lines[i]).group(1))  # type: ignore[union-attr]
                i += 1
            items = "".join(f"<li>{_inline(html.escape(x))}</li>" for x in buf)
            out.append(f"<ul>{items}</ul>")
            continue
        if _OLIST.match(line):
            buf = []
            while i < n and _OLIST.match(lines[i]):
                buf.append(_OLIST.match(lines[i]).group(2))  # type: ignore[union-attr]
                i += 1
            items = "".join(f"<li>{_inline(html.escape(x))}</li>" for x in buf)
            out.append(f"<ol>{items}</ol>")
            continue
        # 普通段落：连续非空行合成一段
        buf = []
        while i < n and lines[i].strip() and not _FENCE.match(lines[i]) \
                and not _HEADING.match(lines[i]) and not _ULIST.match(lines[i]) \
                and not _OLIST.match(lines[i]) and not _QUOTE.match(lines[i]) \
                and not _RULE.match(lines[i]):
            buf.append(lines[i].strip())
            i += 1
        out.append("<p>" + _inline(html.escape(" ".join(buf))) + "</p>")
    return "\n".join(out)
