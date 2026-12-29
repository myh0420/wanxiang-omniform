"""产物在线预览：把输出目录里的文件变成能在浏览器（尤其手机）里直接看的东西。

设计约束（和「本地运行·不上传」一致）：
- 只读、只认调用方已经校验过的产物路径；本模块不解析任何用户输入的名字。
- PDF 按需渲染单页，不整本转图；渲染结果进一个有界内存缓存，避免翻页重复计算。
- 文本类只读前 N 字节，超长直接标 truncated，绝不把 500MB 日志读进内存。
- Markdown 自己做最小渲染，全程先 html.escape 再拼标签，不给产物里的 HTML 任何执行机会。

对外函数：kind_of / pdf_pages / render_pdf_page / read_text / render_markdown，
以及给 docx 用的 office_pdf / office_text（1.62.0：Word 稿子也能在手机上翻页看）。
"""

from __future__ import annotations

import hashlib
import html
import os
import re
import shutil
import subprocess
import threading
import unicodedata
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
# Word 家族与演示文稿：先由 LibreOffice 排成 PDF 页面再逐页渲染。
# 演示文稿天然是「一页一张」，翻页语义与文档一致，所以共用同一条路。
DOC_EXTS = {".docx", ".doc", ".odt", ".rtf", ".wps", ".dotx", ".dot", ".ott"}
SLIDE_EXTS = {".pptx", ".ppt", ".odp"}
OFFICE_EXTS = DOC_EXTS | SLIDE_EXTS
# 表格：xlsx 系由 openpyxl 直读（不占 LibreOffice、秒开）；老 xls / ods
# 先让 LibreOffice 转成 xlsx 再按表格看——转 PDF 会被打印区域切得七零八落。
SHEET_EXTS = {".xlsx", ".xlsm", ".xls", ".ods"}
SHEET_NATIVE = {".xlsx", ".xlsm"}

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
# 缩略图比正文小得多，可以多留一些；分成两套缓存，翻缩略图条时不会把
# 正在看的正文页挤出去（以前共用一份 8 张，滑一遍缩略图就要重新渲正文）。
CACHE_THUMBS = 96
THUMB_WIDTH_MAX = 320
OFFICE_PDF_TIMEOUT = 120.0
OFFICE_PDF_KEEP = 12

_cache: dict[str, bytes] = {}
_cache_order: list[str] = []
_cache_lock = threading.Lock()
_thumb_cache: dict[str, bytes] = {}
_thumb_order: list[str] = []
_thumb_lock = threading.Lock()

# 同一个产物可能被两个请求同时要求「排成页面」：串行化，别让 LibreOffice 互相打架
_office_locks: dict[str, threading.Lock] = {}
_office_locks_guard = threading.Lock()


def kind_of(path: Path) -> str:
    """产物属于哪一类预览：pdf / image / text / markdown / audio / video / document / sheet / none。

    document 表示「得先排版成页面」的富文本与演示文稿（docx、pptx 等）：能排就按
    PDF 逐页看，排不了（没装 LibreOffice）就退成文字预览。
    sheet 表示表格：直接按行列读出来渲染成 HTML 表，不转页面。
    """
    ext = path.suffix.lower()
    if ext in PDF_EXTS:
        return "pdf"
    if ext in IMAGE_EXTS:
        return "image"
    if ext in MARKDOWN_EXTS:
        return "markdown"
    if ext in OFFICE_EXTS:
        return "document"
    if ext in SHEET_EXTS:
        return "sheet"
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


def _remember(key: str, data: bytes, thumb: bool) -> None:
    store = _thumb_cache if thumb else _cache
    order = _thumb_order if thumb else _cache_order
    lock = _thumb_lock if thumb else _cache_lock
    cap = CACHE_THUMBS if thumb else CACHE_PAGES
    with lock:
        store[key] = data
        order.append(key)
        while len(order) > cap:
            old = order.pop(0)
            store.pop(old, None)


def _recall(key: str, thumb: bool) -> bytes | None:
    store = _thumb_cache if thumb else _cache
    lock = _thumb_lock if thumb else _cache_lock
    with lock:
        return store.get(key)


def render_pdf_page(path: Path, page: int, width: int = 1240,
                    quality: int = 82, fmt: str = "jpeg") -> tuple[bytes, str]:
    """把 PDF 的第 page 页（1 基）渲染成 JPEG。返回 (bytes, mime)。

    宽度按手机屏实际像素给（前端传屏幕宽 × 2，上限 2000），既清楚又不至于
    让一张 A4 变成 8MB 的 PNG。下限放到 80：缩略图导航条要的是小图，
    夹到 320 会让一整条缩略图白占正文页的缓存位。

    fmt 给 png 时直出无损 PNG：预览翻页用 JPEG 省流量，用户点「存本页」要的是
    能直接发人的图，字符边缘不能再压一道 JPEG 噪声。
    """
    try:
        import fitz
    except Exception as exc:  # pragma: no cover - 打包版一定有
        raise ValueError("pyMuPDF missing") from exc
    width = max(80, min(2000, int(width)))
    fmt = "png" if str(fmt).lower() == "png" else "jpeg"
    thumb = width <= THUMB_WIDTH_MAX
    try:
        stat = path.stat()
    except OSError as exc:
        raise ValueError("file gone") from exc
    key = hashlib.sha1(
        f"{path}|{stat.st_mtime_ns}|{stat.st_size}|{page}|{width}|{fmt}".encode()
    ).hexdigest()
    cached = _recall(key, thumb)
    if cached is not None:
        return cached, ("image/png" if fmt == "png" else "image/jpeg")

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
        if fmt == "png":
            data = pix.tobytes("png")
        else:
            data = pix.tobytes("jpeg", jpg_quality=max(50, min(95, quality)))
    _remember(key, data, thumb)
    return data, ("image/png" if fmt == "png" else "image/jpeg")


# 单页文本块上限：叠层是为了「能选中复制」，不是做全文索引，超过这个数
# 说明这页基本是一整块图或超密排版，给前 2500 个已经够用。
TEXT_LAYER_MAX_SPANS = 2500
SEARCH_MAX_HITS = 500


# 字体把整字当成「部首字符」嵌进来时的对照表。这类字符在 Unicode 里分两种：
# 康熙部首（2F00–2FDF）NFKC 会自动折回汉字；而 CJK 部首补充区（2E80–2EFF）
# 里的「⺠」(U+2EA0)、「⻛」(U+2EDB) 这些，NFKC 原样返回，只能自己认。
# 只收确信的常用项：少折一个字只是搜索弱一点，折错一个字就是把原文改错。
_RADICAL_FOLD = {
    "⺠": "民", "⺟": "母", "⺩": "王", "⺮": "竹", "⺼": "肉", "⺾": "草",
    "⺗": "心", "⺘": "手", "⺡": "水", "⺣": "火", "⺨": "犬", "⺬": "示",
    "⺭": "礻", "⺷": "羊", "⺹": "老", "⺿": "草", "⻂": "衣", "⻃": "西",
    "⻄": "西", "⻅": "见", "⻆": "角", "⻈": "讠", "⻊": "足", "⻋": "车",
    "⻌": "辶", "⻍": "辶", "⻎": "辶", "⻏": "阝", "⻐": "钅", "⻓": "长",
    "⻔": "门", "⻖": "阝", "⻗": "雨", "⻘": "青", "⻙": "韦", "⻚": "页",
    "⻛": "风", "⻜": "飞", "⻝": "食", "⻟": "食", "⻠": "食", "⻢": "马",
    "⻣": "骨", "⻤": "鬼", "⻥": "鱼", "⻦": "鸟", "⻧": "卤", "⻨": "麦",
    "⻩": "黄", "⻪": "黾", "⻫": "齐", "⻬": "齐", "⻭": "齿", "⻮": "齿",
    "⻯": "龙", "⻰": "龙", "⻱": "龟", "⻲": "龟", "⻳": "龟",
}


def _fold(text: str) -> str:
    """把 PDF 里常见的「部首形态」字符折成正常汉字。

    不少中文字体把「人」写成（⼈ U+2F08）、「民」写成（⺠ U+2EA0），肉眼一样，
    但复制出来搜「人民」搜不到。

    两步：先查 _RADICAL_FOLD（覆盖 NFKC 不认的那批），再对 CJK 部首与兼容表意
    区做 NFKC。范围之外一个字都不动 —— 全角标点（，。：）和圈号（①②③）整篇
    NFKC 会被改成半角数字，那是把原文改坏，不是修 bug。
    """
    if not text:
        return ""
    folded = []
    for ch in text:
        mapped = _RADICAL_FOLD.get(ch)
        if mapped:
            folded.append(mapped)
            continue
        code = ord(ch)
        if 0x2E80 <= code <= 0x2FDF or 0xF900 <= code <= 0xFAFF:
            norm = unicodedata.normalize("NFKC", ch)
            folded.append(norm if len(norm) == 1 else ch)
        else:
            folded.append(ch)
    return "".join(folded)


def _union_boxes(boxes: list[tuple[float, float, float, float]]):
    """把一串字符的 bbox 合成一个矩形；占位符（0 宽）不参与。"""
    xs = [(box[0], box[2]) for box in boxes if box[2] > box[0]]
    ys = [(box[1], box[3]) for box in boxes if box[3] > box[1]]
    if not xs or not ys:
        return None
    return (min(x[0] for x in xs), min(y[0] for y in ys),
            max(x[1] for x in xs), max(y[1] for y in ys))


def _page_chars(page) -> tuple[str, list[tuple[float, float, float, float]]]:
    """逐字符折叠，拼成一条可搜索的串，同时记住每个字符的位置。

    行末塞一个 \\n 占位：跨行不该被当成同一个词。占位字符的 bbox 是 0 宽，
    合并矩形时会自动跳过。
    """
    parts: list[str] = []
    boxes: list[tuple[float, float, float, float]] = []
    data = page.get_text("rawdict")
    for block in data.get("blocks") or []:
        for line in block.get("lines") or []:
            for span in line.get("spans") or []:
                for ch in span.get("chars") or []:
                    raw = ch.get("c") or ""
                    parts.append(_fold(raw) or "\ufffd")
                    boxes.append(tuple(ch.get("bbox") or (0.0, 0.0, 0.0, 0.0)))
            parts.append("\n")
            boxes.append((0.0, 0.0, 0.0, 0.0))
    return "".join(parts), boxes


def _search_page_folded(page, query: str) -> list[tuple[float, float, float, float]]:
    """按折叠后的字符找词，返回字符级矩形（search_for 找不到时的兜底）。"""
    text, boxes = _page_chars(page)
    needle = _fold(query)
    if not text or not needle:
        return []
    hits = []
    start = 0
    while len(hits) < 200:
        index = text.find(needle, start)
        if index < 0:
            break
        rect = _union_boxes(boxes[index:index + len(needle)])
        if rect:
            hits.append(rect)
        start = index + max(1, len(needle))
    return hits


def pdf_text_layer(path: Path, page: int) -> dict:
    """PDF 某一页的文本块（坐标按页面宽高归一化），给前端叠「可选字」透明层。

    归一化后前端不用关心 pt 与渲染宽度的换算：百分比直接套到图片上即可。
    旋转页（rotation % 360 != 0）的取字坐标系与可见页不同，这里返回空块让
    前端退成只读图 —— 叠一层错位的文字比没有更糟。
    """
    try:
        import fitz
    except Exception as exc:  # pragma: no cover - 打包版一定有
        raise ValueError("pyMuPDF missing") from exc
    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise ValueError("cannot open pdf") from exc
    with doc:
        if page < 1 or page > doc.page_count:
            raise IndexError(f"page {page} out of 1..{doc.page_count}")
        page_obj = doc[page - 1]
        rect = page_obj.rect
        base = {
            "page": page,
            "width": round(rect.width, 2),
            "height": round(rect.height, 2),
        }
        rotation = int(page_obj.rotation or 0) % 360
        if rotation:
            return {**base, "rotation": rotation, "spans": [], "truncated": False}
        width = max(1.0, float(rect.width))
        height = max(1.0, float(rect.height))
        try:
            data = page_obj.get_text("dict")
        except Exception:
            return {**base, "rotation": 0, "spans": [], "truncated": False}
        spans: list[dict] = []
        for block in data.get("blocks") or []:
            for line in block.get("lines") or []:
                for span in line.get("spans") or []:
                    text = span.get("text") or ""
                    if not text.strip():
                        continue
                    x0, y0, x1, y1 = span.get("bbox") or (0, 0, 0, 0)
                    spans.append({
                        "x": round((x0 - rect.x0) / width, 5),
                        "y": round((y0 - rect.y0) / height, 5),
                        "w": round((x1 - x0) / width, 5),
                        "h": round((y1 - y0) / height, 5),
                        "s": round(float(span.get("size") or 0) / height, 5),
                        "t": _fold(text) or text,
                    })
                    if len(spans) >= TEXT_LAYER_MAX_SPANS:
                        return {**base, "rotation": 0, "spans": spans, "truncated": True}
        return {**base, "rotation": 0, "spans": spans, "truncated": False}


def pdf_search(path: Path, query: str) -> dict:
    """全篇找关键字，返回每页命中的矩形（与文本层同一套归一化坐标）。

    PyMuPDF 的 search_for 中文与拉丁都认；命中超过 SEARCH_MAX_HITS 就停，
    并用 truncated 说明还有没数完的页，避免一本 500 页的书把响应撑爆。
    """
    query = (query or "").strip()
    if not query:
        return {"query": "", "pages": [], "total": 0, "truncated": False}
    try:
        import fitz
    except Exception as exc:  # pragma: no cover
        raise ValueError("pyMuPDF missing") from exc
    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise ValueError("cannot open pdf") from exc
    hits: list[dict] = []
    total = 0
    truncated = False
    with doc:
        for index in range(doc.page_count):
            page_obj = doc[index]
            if int(page_obj.rotation or 0) % 360:
                continue                    # 旋转页取字坐标不同，跳过（宁可少命中）
            rect = page_obj.rect
            width = max(1.0, float(rect.width))
            height = max(1.0, float(rect.height))
            try:
                raw_hits = page_obj.search_for(query)
            except Exception:
                raw_hits = []
            hit_boxes = [(rect_hit.x0, rect_hit.y0, rect_hit.x1, rect_hit.y1)
                         for rect_hit in raw_hits]
            if not hit_boxes:
                # 原样搜不到时按折叠字符再搜一遍：有些中文字体把「人」存成康熙
                # 部首（⼈），用户搜「人民」本来一个也搜不到
                hit_boxes = _search_page_folded(page_obj, query)
            if not hit_boxes:
                continue
            items = []
            for x0, y0, x1, y1 in hit_boxes:
                items.append([
                    round((x0 - rect.x0) / width, 5),
                    round((y0 - rect.y0) / height, 5),
                    round((x1 - x0) / width, 5),
                    round((y1 - y0) / height, 5),
                ])
                total += 1
                if total >= SEARCH_MAX_HITS:
                    truncated = True
                    break
            hits.append({"page": index + 1, "rects": items})
            if truncated:
                break
    return {"query": query, "pages": hits, "total": total, "truncated": truncated}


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


# ---------------------------------------------------------------- 富文本（docx 等）
#
# 「点开就看」对 Word 稿子同样成立，但 docx 没有页面概念——它的分页是排版器算
# 出来的。所以走的是项目本来就是必需能力的 LibreOffice：先把产物排成一份临时
# PDF，再复用上面的逐页渲染。排好的 PDF 落在 .runtime/preview_pdf 里缓存，
# 同一个文件第二次点预览直接秒开；排不了（机器上没装 LibreOffice）就退回抽正文。

def _office_cache_dir() -> Path:
    from paths import BASE_ROOT

    return BASE_ROOT / ".runtime" / "preview_pdf"


def _office_key(path: Path) -> str:
    stat = path.stat()
    return hashlib.sha1(
        f"{path}|{stat.st_mtime_ns}|{stat.st_size}".encode()
    ).hexdigest()[:16]


def _office_lock(key: str) -> threading.Lock:
    with _office_locks_guard:
        lock = _office_locks.get(key)
        if lock is None:
            lock = _office_locks[key] = threading.Lock()
        return lock


def _soffice_running() -> bool:
    """有没有活着的 soffice 进程。判断不了就当它在跑——宁可多等，不删别人的锁。

    tasklist 在中文 Windows 上按 GBK 输出（「信息: 没有运行的任务匹配…」），
    严格按 UTF-8 解码会在读线程里抛异常、stdout 直接变成 None，于是「明明在跑」
    被判成没跑，接着误删正在用的 profile 锁。这里必须给 errors="replace"。
    """
    try:
        if os.name == "nt":
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            out = subprocess.run(
                ["tasklist", "/FI", "IMAGENAME eq soffice.bin", "/NH"],
                capture_output=True, text=True, encoding="utf-8", errors="replace",
                timeout=15, creationflags=flags,
            )
            return "soffice.bin" in (out.stdout or "").lower()
        out = subprocess.run(
            ["pgrep", "-f", "soffice.bin"], capture_output=True, timeout=15,
        )
        return out.returncode == 0
    except Exception:
        return True


def _clear_stale_profile_lock(profile: Path) -> None:
    """LibreOffice 被强杀 / 崩溃后会留下 profile 下的 .lock，它不检查进程是否真在跑，
    下次启动会去连那个不存在的实例，一直等到超时（实测 180 秒白等）。
    这一步在持有转换锁时做，所以不会误删真正在用的锁。"""
    lock = profile / ".lock"
    if not lock.exists() or _soffice_running():
        return
    try:
        if lock.is_dir():
            shutil.rmtree(lock, ignore_errors=True)
        else:
            lock.unlink()
    except OSError:
        pass


def _prune_office_cache(cache_dir: Path) -> None:
    """只留最近用过的若干份，别让预览缓存把磁盘吃满。"""
    try:
        files = [p for p in cache_dir.iterdir()
                 if p.is_file() and p.suffix.lower() in (".pdf", ".xlsx")]
    except OSError:
        return
    if len(files) <= OFFICE_PDF_KEEP:
        return
    files.sort(key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[OFFICE_PDF_KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass


def office_convert(path: Path, target_ext: str) -> tuple[Path | None, str | None, str | None]:
    """把富文本产物交给 LibreOffice 转成 target_ext（pdf / xlsx）。返回 (缓存文件, 错误码, 原因)。

    不抛异常：转不出来是常见情况（机器上没装 LibreOffice），调用方据此降级，
    而不是给用户一个 500。同一份源文件、同一个目标格式，第二次直接命中磁盘缓存。
    """
    try:
        stat = path.stat()
    except OSError:
        return None, "preview.failed", None
    if stat.st_size <= 0:
        return None, "preview.failed", None

    cache_dir = _office_cache_dir()
    cache_dir.mkdir(parents=True, exist_ok=True)
    key = _office_key(path)
    target = cache_dir / f"{key}.{target_ext.lower()}"

    if target.is_file() and target.stat().st_size > 0:
        os.utime(target, None)  # 续命，供 LRU 排序
        return target, None, None

    with _office_lock(f"{key}.{target_ext.lower()}"):
        # 双检：等锁期间别的请求可能已经排好了
        if target.is_file() and target.stat().st_size > 0:
            os.utime(target, None)
            return target, None, None

        from paths import BASE_ROOT

        _clear_stale_profile_lock(BASE_ROOT / ".runtime" / "lo_profile")

        from domain.model import DOCUMENT, Format, Job
        from infrastructure.engines.document import DocumentEngine

        tmp = cache_dir / f"{key}.part{os.getpid()}{threading.get_ident()}.{target_ext.lower()}"
        job = Job(sources=[path], target_format=Format(target_ext, DOCUMENT))
        try:
            res = DocumentEngine().convert_office_to(job, path, tmp, target_ext)
        except Exception as exc:  # 引擎层任何意外都降级，不让预览把整个请求打挂
            tmp.unlink(missing_ok=True)
            return None, "preview.office_failed", str(exc)[:200]
        if not getattr(res, "ok", False) or not tmp.is_file() or tmp.stat().st_size <= 0:
            tmp.unlink(missing_ok=True)
            code = getattr(res, "error_code", None) or "preview.office_failed"
            detail = getattr(res, "error", None) or ""
            if code == "engine.libreoffice_missing":
                code = "preview.office_no_engine"
            return None, code, str(detail)[:200]
        try:
            os.replace(tmp, target)
        except OSError as exc:
            tmp.unlink(missing_ok=True)
            return None, "preview.office_failed", str(exc)[:200]
        _prune_office_cache(cache_dir)
        return target, None, None


def office_pdf(path: Path) -> tuple[Path | None, str | None, str | None]:
    """把 docx / pptx 等排成 PDF 页面供预览。"""
    return office_convert(path, "pdf")


def office_xlsx(path: Path) -> tuple[Path | None, str | None, str | None]:
    """把老 xls / ods 转成 xlsx，交给同一套表格读取逻辑。"""
    return office_convert(path, "xlsx")


# ---------------------------------------------------------------- 表格（xlsx 等）
#
# 表格不转页面：按行列读出来拼成 HTML 表更实用——能滚、能横着看宽表、不用等
# LibreOffice。上限按「人是来看结果的、不是来翻底稿的」定：300 行 × 40 列，
# 超出就明说截断了，而不是把十万行塞进浏览器。
MAX_SHEET_ROWS = 300
MAX_SHEET_COLS = 40
MAX_SHEETS = 8


def _cell_text(value: object) -> str:
    """单元格 → 纯文本。日期按 ISO，浮点去掉浮点误差尾巴，超长截断。"""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if value != 0 and abs(value) >= 1e-12 and float(value).is_integer():
            return str(int(value))
        return f"{value:.10g}"
    try:
        from datetime import date, datetime, time

        if isinstance(value, datetime):
            stamp = value.strftime("%Y-%m-%d %H:%M:%S")
            # 零点的时间没信息量，只留日期（用 endswith 判断，别用 rstrip：
            # rstrip(" 00:00:00") 是按字符集剥，会把 "14:30:00" 剥成 "14:3"）
            if stamp.endswith(" 00:00:00"):
                return stamp[:10]
            return stamp
        if isinstance(value, date):
            return value.strftime("%Y-%m-%d")
        if isinstance(value, time):
            return value.strftime("%H:%M:%S")
    except Exception:
        pass
    return str(value)[:200]


def read_sheet(path: Path) -> tuple[list[dict], bool]:
    """读表格产物（先看后缀决定要不要先转 xlsx）。返回 (工作表列表, 是否截断)。

    每项：{name, rows: [[文本, ...], ...], rows_total, cols_total, truncated}
    """
    if path.suffix.lower() not in SHEET_NATIVE:
        converted, _code, _detail = office_xlsx(path)
        if converted is None:
            return [], False
        path = converted

    try:
        from openpyxl import load_workbook
    except Exception:
        return [], False
    try:
        wb = load_workbook(str(path), read_only=True, data_only=True)
    except Exception:
        return [], False

    out: list[dict] = []
    truncated_any = False
    try:
        for sheet in wb.worksheets[:MAX_SHEETS]:
            rows: list[list[str]] = []
            rows_total = int(sheet.max_row or 0)
            cols_total = int(sheet.max_column or 0)
            for row in sheet.iter_rows(max_row=MAX_SHEET_ROWS,
                                       max_col=MAX_SHEET_COLS,
                                       values_only=True):
                rows.append([_cell_text(v) for v in row])
            # 末尾的空行、右侧的空列没有信息量，留着只会撑出一片空白
            while rows and not any(cell.strip() for cell in rows[-1]):
                rows.pop()
            width = max((len(r) for r in rows), default=0)
            last = -1
            for r in rows:
                for i, cell in enumerate(r):
                    if cell.strip() and i > last:
                        last = i
            if width and last < 0:
                rows = []
            elif width and last + 1 < width:
                for r in rows:
                    del r[last + 1:]
            truncated = rows_total > MAX_SHEET_ROWS or cols_total > MAX_SHEET_COLS
            truncated_any = truncated_any or truncated
            out.append({
                "name": sheet.title,
                "rows": rows,
                "rows_total": rows_total,
                "cols_total": cols_total,
                "truncated": truncated,
            })
    finally:
        try:
            wb.close()
        except Exception:
            pass
    return out, truncated_any


def _heading_level(para) -> int:
    try:
        name = (para.style.name or "").strip()
    except Exception:
        return 0
    m = re.search(r"(\d+)", name)
    if not m:
        return 0
    low = name.lower()
    if low.startswith("heading") or low.startswith("title") or name.startswith("标题"):
        return max(1, min(6, int(m.group(1))))
    return 0


def office_text(path: Path, limit: int = TEXT_MAX_CHARS) -> str:
    """把 docx 正文抽成 Markdown，给「机器上没装 LibreOffice」的情况兜底。

    只认 docx / dotx（python-docx 的射程）；odt / rtf 抽不了就返回空串。
    段落顺序按 body 里的实际顺序走，表格才不会全跑到末尾。

    limit 是字符上限：预览只给前面一屏，导出全文时调用方会传大得多的值。
    """
    if path.suffix.lower() not in (".docx", ".dotx"):
        return ""
    try:
        import docx
        from docx.table import Table
        from docx.text.paragraph import Paragraph
    except Exception:
        return ""
    try:
        doc = docx.Document(str(path))
    except Exception:
        return ""

    out: list[str] = []
    used = 0
    try:
        children = list(doc.element.body.iterchildren())
    except Exception:
        return ""
    for child in children:
        tag = child.tag.rsplit("}", 1)[-1] if "}" in child.tag else child.tag
        line = ""
        if tag == "p":
            para = Paragraph(child, doc)
            text = (para.text or "").strip()
            if not text:
                continue
            level = _heading_level(para)
            line = f"{'#' * level} {text}" if level else text
        elif tag == "tbl":
            table = Table(child, doc)
            rows: list[str] = []
            for row in table.rows:
                cells = [c.text.replace("\n", " ").strip() for c in row.cells]
                rows.append("| " + " | ".join(cells) + " |")
            if not rows:
                continue
            sep = "| " + " | ".join("-" for _ in table.rows[0].cells) + " |"
            line = "\n".join([rows[0], sep] + rows[1:])
        if not line:
            continue
        out.append(line)
        used += len(line)
        if used > limit:
            out.append("…（正文过长，只显示前面一部分）")
            break
    return "\n\n".join(out)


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


# ---------------------------------------------------------------- 整份导出纯文本
#
# 「复制本页」只解决一页；整份稿子要拿到别处（送校对、查重、喂翻译、存档），
# 得一次拿完。这里只管抽取，落盘/下载交给调用方：同一份逻辑将来 CLI 也能用。
# 上限比预览宽松得多——预览是一屏，导出是一份文件。

EXPORT_MAX_CHARS = 4_000_000
EXPORT_MAX_PAGES = 3_000


def _read_full_text(path: Path) -> tuple[str, bool]:
    """按上限读整个文本文件。编码顺序与 read_text 一致，但不在 20 万字处截断。

    上限按字节卡，所以切断点可能落在多字节字符中间：解码失败时逐字节回退，
    最多退三次（UTF-8 与 GB18030 的单字都不超过 3 字节）；再不行才用 latin-1
    兜底，绝不能因为尾巴上半个字就让整份文件变成乱码。
    """
    limit = EXPORT_MAX_CHARS * 4
    with open(path, "rb") as fh:
        raw = fh.read(limit + 1)
    truncated = len(raw) > limit
    raw = raw[:limit]
    text = ""
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        probe = raw
        for _ in range(4):
            try:
                text = probe.decode(enc)
                break
            except UnicodeDecodeError:
                probe = probe[:-1]
        if text:
            break
    if not text:
        text = raw.decode("latin-1", errors="replace")
    if len(text) > EXPORT_MAX_CHARS:
        text = text[:EXPORT_MAX_CHARS]
        truncated = True
    return text.replace("\r\n", "\n").replace("\r", "\n"), truncated


def _page_plain_lines(page) -> list[str]:
    """一页的纯文本行：按 span 的实际横向位置拼，行内顺序才不会因 span 乱序打乱。

    旋转页照样能取字——导出只要文本，不需要坐标，比预览的透明层宽松。
    """
    try:
        data = page.get_text("dict")
    except Exception:
        return []
    lines: list[str] = []
    for block in data.get("blocks") or []:
        if block.get("type") not in (0, None):
            continue
        for line in block.get("lines") or []:
            spans = [s for s in line.get("spans") or [] if (s.get("text") or "").strip()]
            if not spans:
                continue
            spans.sort(key=lambda s: (s.get("bbox") or (0, 0, 0, 0))[0])
            text = _fold("".join(s.get("text") or "" for s in spans)).rstrip()
            if text:
                lines.append(text)
    return lines


def _pdf_full_text(path: Path) -> tuple[int, str, bool]:
    """逐页拼全文。返回 (参与拼装的页数, 文本, 是否被上限截断)。"""
    try:
        import fitz
    except Exception as exc:  # pragma: no cover - 打包版一定有
        raise ValueError("pyMuPDF missing") from exc
    try:
        doc = fitz.open(path)
    except Exception as exc:
        raise ValueError("cannot open pdf") from exc
    pages = 0
    used = 0
    truncated = False
    chunks: list[str] = []
    with doc:
        total = int(doc.page_count)
        for index in range(min(total, EXPORT_MAX_PAGES)):
            try:
                lines = _page_plain_lines(doc[index])
            except Exception:
                lines = []
            pages += 1
            block = "\n".join(lines).strip("\n")
            if block:
                chunks.append(block)
                used += len(block)
            # 到量就停：剩下的页不再解析，省得一本 800 页的书卡住请求
            if used >= EXPORT_MAX_CHARS:
                truncated = True
                break
        if total > EXPORT_MAX_PAGES:
            truncated = True
    text = "\n\n".join(chunks)
    if len(text) > EXPORT_MAX_CHARS:
        text = text[:EXPORT_MAX_CHARS]
        truncated = True
    return pages, text, truncated


def document_text(path: Path) -> dict:
    """整份产物抽成纯文本。不认识、抽不出内容都抛 ValueError。

    返回 {text, pages, sheets, truncated, note}：
    - pages / sheets 只用来写提示（「已导出 12 页」「3 个工作表」），不影响 text；
    - note 是词条键：排版引擎缺失时退回抽正文，得让用的人知道版面信息没了。
    表格按 TSV：制表符分隔、一行一条记录，Excel 粘回去就能对成表。
    """
    kind = kind_of(path)
    text = ""
    pages = 0
    sheets = 0
    truncated = False
    note = ""

    if kind in ("text", "markdown"):
        text, truncated = _read_full_text(path)
    elif kind == "sheet":
        books, cut = read_sheet(path)
        if not books:
            raise ValueError("sheet unreadable")
        sheets = len(books)
        chunks: list[str] = []
        for book in books:
            rows = book.get("rows") or []
            if not rows:
                continue
            if len(books) > 1:
                chunks.append(f"===== {book.get('name') or 'Sheet'} =====")
            width = max(len(row) for row in rows)
            for row in rows:
                cells = [
                    (cell or "").replace("\t", " ").replace("\r", " ").replace("\n", " ").strip()
                    for cell in row
                ]
                cells += [""] * (width - len(cells))
                chunks.append("\t".join(cells).rstrip())
            chunks.append("")
        text = "\n".join(chunks).strip("\n")
        truncated = truncated or bool(cut)
    elif kind in ("pdf", "document"):
        if kind == "pdf":
            pdf: Path | None = path
            detail = ""
        else:
            pdf, _code, detail = office_pdf(path)
        if pdf is not None:
            pages, text, truncated = _pdf_full_text(pdf)
        else:
            # 排不了版面：docx 还能用 python-docx 抽正文，其余（pptx/odt/rtf）真没辙
            text = office_text(path, limit=EXPORT_MAX_CHARS)
            if not text:
                raise ValueError("office layout unavailable: " + (detail or ""))
            note = "preview.exportNoteText"
    else:
        raise ValueError("unsupported kind: " + kind)

    if not text.strip():
        raise ValueError("no text")
    return {
        "text": text,
        "pages": pages,
        "sheets": sheets,
        "truncated": truncated,
        "note": note,
    }
