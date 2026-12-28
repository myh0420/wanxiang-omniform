"""产物抽检：转完再验一遍，别把「双击打不开」的文件报成完成。

设计口径：
- 只做结构检查（能不能打开、有没有内容），不做内容等价性比对；
- 判断不确定时一律放行 —— 宁可漏报，不可把好产物标成坏；
- 任何异常都吞掉并当作「没验成」，绝不因为校验本身让任务失败；
- 大文件只读容器头部，不解码整份数据。

返回 (code, params)：code 为 None 表示通过；调用方按 code + params 本地化。
"""
from __future__ import annotations

import json
import shutil
import subprocess
import zipfile
from pathlib import Path

# 深检上限：超过这个体积的文本/表格只查非空，避免「转完还要等它读完」
MAX_TEXT_BYTES = 8 * 1024 * 1024
# 整图解码的上限：再大就只看头部尺寸，不为校验把内存吃满
MAX_IMAGE_DECODE_BYTES = 40 * 1024 * 1024
# 目录产物（解压、逐页转图、分卷）抽查的条目数
DIR_SAMPLE = 50

_OFFICE_MEMBERS = {
    "docx": ("word/document.xml",),
    "docm": ("word/document.xml",),
    "xlsx": ("xl/workbook.xml",),
    "xlsm": ("xl/workbook.xml",),
    "pptx": ("ppt/presentation.xml",),
    "pptm": ("ppt/presentation.xml",),
    "odt": ("content.xml",),
    "ods": ("content.xml",),
    "odp": ("content.xml",),
    "epub": ("META-INF/container.xml",),
    "vsdx": ("visio/document.xml",),
}

_IMAGE_EXTS = {
    "png", "jpg", "jpeg", "webp", "gif", "bmp", "tif", "tiff", "tga", "ppm",
    "pgm", "pcx", "dds", "jp2", "jxl", "heic", "heif", "avif", "exr", "hdr",
}

_MEDIA_EXTS = {
    "mp4", "mkv", "mov", "avi", "wmv", "flv", "ts", "mxf", "m2ts", "webm",
    "mp3", "wav", "flac", "aac", "m4a", "ogg", "opus", "wma", "aiff", "aif",
    "alac", "amr", "ac3", "dts", "mka",
}

_ZIP_EXTS = {"zip", "docx", "docm", "xlsx", "xlsm", "pptx", "pptm",
             "odt", "ods", "odp", "epub", "vsdx", "jar"}

_JSON_EXTS = {"json", "jsonl", "yaml", "yml", "toml", "xml"}

# 纯文本类：只判「有没有字」。转出来的 txt/md/字幕全是空白，等于没转成功
_PLAIN_TEXT_EXTS = {"txt", "md", "markdown", "csv", "tsv", "srt", "vtt",
                    "ass", "ttml", "sbv", "sami", "lrc", "html", "htm"}


def _probe_ffprobe() -> str | None:
    """找一个能用的 ffprobe：优先工程内置，其次 PATH。"""
    try:
        from paths import BASE_ROOT

        for name in ("ffprobe.exe", "ffprobe"):
            candidate = Path(BASE_ROOT) / "tools" / "ffmpeg" / name
            if candidate.is_file():
                return str(candidate)
    except Exception:
        pass
    return shutil.which("ffprobe")


def _verify_image(path: Path) -> tuple[str | None, dict]:
    from PIL import Image

    with Image.open(path) as im:
        width, height = im.size
        if width <= 0 or height <= 0:
            return "verify.broken", {"detail": "0x0"}
        if path.stat().st_size <= MAX_IMAGE_DECODE_BYTES:
            im.load()          # 头部正常但数据被截断时，这里才会抛
    return None, {}


def _verify_pdf(path: Path) -> tuple[str | None, dict]:
    import fitz

    doc = fitz.open(path)
    try:
        if doc.needs_pass:
            return None, {}      # 加密属用户选择，不算坏
        pages = doc.page_count
        if pages <= 0:
            return "verify.broken", {"detail": "0 pages"}
    finally:
        doc.close()
    return None, {}


def _verify_zip_members(path: Path, ext: str) -> tuple[str | None, dict]:
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        if not names:
            return "verify.empty_container", {"detail": "0 entries"}
        required = _OFFICE_MEMBERS.get(ext)
        if required:
            for member in required:
                if member not in names:
                    return "verify.broken", {"detail": f"missing {member}"}
    return None, {}


def _verify_archive(path: Path, ext: str) -> tuple[str | None, dict]:
    if ext in ("zip",):
        return _verify_zip_members(path, ext)
    if ext == "7z":
        import py7zr

        with py7zr.SevenZipFile(path, mode="r") as zf:
            if not zf.getnames():
                return "verify.empty_container", {"detail": "0 entries"}
        return None, {}
    if ext in ("tar", "tar.gz", "tgz", "tar.xz", "txz", "tar.bz2", "tar.zst"):
        import tarfile

        with tarfile.open(path, "r:*") as tf:
            if tf.next() is None:
                return "verify.empty_container", {"detail": "0 entries"}
        return None, {}
    # gz/xz/bz2/zst/br/lz4 是单文件压缩，没有目录可查，只验非空
    return None, {}


def _verify_media(path: Path) -> tuple[str | None, dict]:
    probe = _probe_ffprobe()
    if not probe:
        return None, {}          # 没有 ffprobe 就不猜
    try:
        out = subprocess.run(
            [probe, "-v", "error", "-show_entries", "format=duration",
             "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=20,
        )
    except (OSError, subprocess.SubprocessError):
        return None, {}
    if out.returncode != 0:
        return "verify.broken", {"detail": "ffprobe failed"}
    text = (out.stdout or "").strip()
    try:
        duration = float(text) if text else 0.0
    except ValueError:
        return None, {}
    if duration <= 0:
        return "verify.broken", {"detail": "0s"}
    return None, {}


def _verify_structured(path: Path, ext: str) -> tuple[str | None, dict]:
    if path.stat().st_size > MAX_TEXT_BYTES:
        return None, {}
    text = path.read_text(encoding="utf-8", errors="replace")
    if not text.strip():
        return "verify.empty", {}
    if ext == "json":
        json.loads(text)
    elif ext == "jsonl":
        first = next((line for line in text.splitlines() if line.strip()), "")
        json.loads(first)
    elif ext in ("yaml", "yml"):
        import yaml

        yaml.safe_load(text)
    elif ext == "toml":
        import tomllib

        tomllib.loads(text)
    elif ext == "xml":
        import xml.etree.ElementTree as ET

        ET.fromstring(text)
    return None, {}


def _verify_plain_text(path: Path) -> tuple[str | None, dict]:
    """纯文本只看有没有字；太大就跳过读全文。"""
    if path.stat().st_size > MAX_TEXT_BYTES:
        return None, {}
    if not path.read_text(encoding="utf-8", errors="replace").strip():
        return "verify.empty", {}
    return None, {}


def _verify_font(path: Path) -> tuple[str | None, dict]:
    from fontTools.ttLib import TTFont

    font = TTFont(str(path), lazy=True)
    try:
        if "glyf" not in font and "CFF " not in font and "CFF2" not in font:
            return "verify.broken", {"detail": "no outlines"}
        if font["maxp"].numGlyphs <= 0:
            return "verify.broken", {"detail": "0 glyphs"}
    finally:
        font.close()
    return None, {}


def _verify_directory(path: Path) -> tuple[str | None, dict]:
    """目录产物：解压结果、逐页转图、分卷包都得至少有一个非空条目。"""
    count = 0
    try:
        for entry in path.iterdir():
            if entry.name.startswith("."):
                continue
            count += 1
            if entry.is_file() and entry.stat().st_size == 0:
                return "verify.empty", {"detail": entry.name}
            if count >= DIR_SAMPLE:
                break
    except OSError:
        return None, {}
    if count == 0:
        return "verify.empty", {}
    return None, {}


def verify_output(path: Path, target_ext: str, category: str) -> tuple[str | None, dict]:
    """抽检一个产物；返回 (code, params)，code 为 None 表示通过。

    任何检查器自身的问题都返回 (None, {})：校验失败不等于转换失败，
    这里宁可不说话，也不给用户一个假警报。
    """
    ext = str(target_ext or "").lower().lstrip(".")
    try:
        path = Path(path)
        if path.is_dir():
            return _verify_directory(path)
        if not path.exists():
            return "verify.missing", {}
        if path.stat().st_size == 0:
            return "verify.empty", {}

        if ext == "pdf":
            return _verify_pdf(path)
        if ext in _OFFICE_MEMBERS:
            return _verify_zip_members(path, ext)
        if ext in _IMAGE_EXTS:
            return _verify_image(path)
        if ext in _MEDIA_EXTS:
            return _verify_media(path)
        if ext in _ZIP_EXTS:
            return _verify_archive(path, ext)
        if ext in ("7z", "tar", "tar.gz", "tgz", "tar.xz", "txz",
                   "tar.bz2", "tar.zst"):
            return _verify_archive(path, ext)
        if ext in _JSON_EXTS:
            return _verify_structured(path, ext)
        if ext in _PLAIN_TEXT_EXTS:
            return _verify_plain_text(path)
        if ext in ("ttf", "otf", "woff", "woff2"):
            return _verify_font(path)
        return None, {}
    except ImportError:        # 缺少解析库（fitz/PIL/py7zr/fontTools/yaml）不算产物坏
        return None, {}
    except Exception:          # 打不开 / 结构坏：都算检出问题的一种
        return "verify.broken", {"detail": ext or category}
