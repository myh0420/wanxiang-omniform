"""OCR 后端：RapidOCR → Windows 内置 OCR → Tesseract，按可用性自动回退。

设计要点：
- 三家都是**可选件**，谁也不进硬依赖；缺失时给中文安装指引，不抛异常。
- 统一返回「行 + 像素坐标」，上层的 PDF 文字层与 TXT 都吃这一种结构。
- Windows 内置 OCR 会把中文按字拆开加空格，这里统一做去空格清洗；
  代价是可能把「第 1 页」这类中英混排粘成一体，属于可接受的取舍。
"""
from __future__ import annotations

import re
import tempfile
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Line:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float = 1.0

    @property
    def height(self) -> float:
        return max(1.0, self.y1 - self.y0)


_CJK = r"\u3400-\u9fff\uf900-\ufaff"
_SPACE_BETWEEN_CJK = re.compile(f"(?<=[{_CJK}])\\s+(?=[{_CJK}])")
_SPACE_BEFORE_PUNCT = re.compile(r"\s+(?=[，。；：！？、）（】【》”’])")


def _tidy(text: str) -> str:
    value = str(text or "").strip()
    value = _SPACE_BETWEEN_CJK.sub("", value)
    value = _SPACE_BEFORE_PUNCT.sub("", value)
    return re.sub(r"[ \t]{2,}", " ", value)


# ---------------------------------------------------------------- RapidOCR
def _rapidocr_module():
    # 打包版把附加包解到 tools/ocr，导入前必须先挂 path
    try:
        from .ocrpack import ensure_tool_path

        ensure_tool_path()
    except ImportError:  # pragma: no cover - 极端导入顺序
        pass
    try:
        from rapidocr_onnxruntime import RapidOCR  # noqa: F401
    except Exception:
        return None
    return RapidOCR


_rapid_engine = None


def _rapidocr(image, lang: str) -> tuple[list[Line], str | None]:
    global _rapid_engine
    RapidOCR = _rapidocr_module()
    if RapidOCR is None:
        return [], "RapidOCR 不可用"
    import numpy as np

    if _rapid_engine is None:
        _rapid_engine = RapidOCR()      # 首次加载模型约几十秒，之后复用
    result, _elapse = _rapid_engine(np.asarray(image.convert("RGB")))
    lines: list[Line] = []
    for item in result or []:
        box, text, score = item[0], item[1], item[2]
        xs = [float(p[0]) for p in box]
        ys = [float(p[1]) for p in box]
        cleaned = _tidy(text)
        if not cleaned:
            continue
        try:
            conf = float(score)
        except (TypeError, ValueError):
            conf = 1.0
        lines.append(Line(cleaned, min(xs), min(ys), max(xs), max(ys), conf))
    return lines, None


# ---------------------------------------------------------------- Windows OCR
def _winocr_ready() -> bool:
    try:
        import winrt.windows.media.ocr  # noqa: F401
    except Exception:
        return False
    return True


def _winocr(image, lang: str) -> tuple[list[Line], str | None]:
    import asyncio

    from winrt.windows.graphics.imaging import BitmapDecoder
    from winrt.windows.media.ocr import OcrEngine
    from winrt.windows.storage import FileAccessMode, StorageFile

    async def _run(path: str):
        file = await StorageFile.get_file_from_path_async(path)
        stream = await file.open_async(FileAccessMode.READ)
        decoder = await BitmapDecoder.create_async(stream)
        bitmap = await decoder.get_software_bitmap_async()
        engine = None
        tag = "en-US" if lang in ("en", "eng") else "zh-Hans-CN"
        try:
            from winrt.windows.globalization import Language

            engine = OcrEngine.try_create_from_language(Language(tag))
        except Exception:
            engine = None
        if engine is None:
            engine = OcrEngine.try_create_from_user_profile_languages()
        if engine is None:
            raise RuntimeError("系统未安装任何 OCR 语言包")
        return await engine.recognize_async(bitmap)

    # WinRT 只吃绝对路径：先落一个临时 PNG，用完就删
    tmp = Path(tempfile.mkdtemp(prefix="omniform_ocr_")) / "page.png"
    try:
        image.convert("RGB").save(tmp, format="PNG")
        result = asyncio.run(_run(str(tmp)))
    except Exception as exc:
        return [], f"Windows 内置 OCR 失败：{exc}"
    finally:
        try:
            tmp.unlink(missing_ok=True)
            tmp.parent.rmdir()
        except OSError:
            pass

    lines: list[Line] = []
    for line in result.lines:
        words = list(line.words)
        if not words:
            continue
        xs0 = [w.bounding_rect.x for w in words]
        ys0 = [w.bounding_rect.y for w in words]
        xs1 = [w.bounding_rect.x + w.bounding_rect.width for w in words]
        ys1 = [w.bounding_rect.y + w.bounding_rect.height for w in words]
        cleaned = _tidy(line.text)
        if not cleaned:
            continue
        lines.append(Line(cleaned, min(xs0), min(ys0), max(xs1), max(ys1), 0.8))
    lines.sort(key=lambda ln: (round(ln.y0 / 8), ln.x0))
    return lines, None


# ---------------------------------------------------------------- Tesseract
def _tesseract_ready() -> bool:
    try:
        import pytesseract
    except Exception:
        return False
    try:
        pytesseract.get_tesseract_version()
    except Exception:
        return False
    return True


def _tesseract(image, lang: str) -> tuple[list[Line], str | None]:
    import pytesseract
    from pytesseract import Output

    code = {"ch": "chi_sim", "en": "eng", "auto": "chi_sim+eng"}.get(
        str(lang or "auto").lower(), "chi_sim+eng")
    try:
        data = pytesseract.image_to_data(
            image.convert("RGB"), lang=code, output_type=Output.DICT)
    except Exception as exc:
        return [], f"Tesseract 识别失败：{exc}"
    grouped: dict[tuple, list[int]] = {}
    for i, text in enumerate(data.get("text", [])):
        if not str(text).strip():
            continue
        key = (data["page_num"][i], data["block_num"][i],
               data["par_num"][i], data["line_num"][i])
        grouped.setdefault(key, []).append(i)
    lines: list[Line] = []
    for key in sorted(grouped):
        idxs = grouped[key]
        words = [str(data["text"][i]) for i in idxs]
        xs0 = [data["left"][i] for i in idxs]
        ys0 = [data["top"][i] for i in idxs]
        xs1 = [data["left"][i] + data["width"][i] for i in idxs]
        ys1 = [data["top"][i] + data["height"][i] for i in idxs]
        cleaned = _tidy(" ".join(words))
        if not cleaned:
            continue
        conf = max(float(data["conf"][i]) for i in idxs) / 100.0
        lines.append(Line(cleaned, min(xs0), min(ys0), max(xs1), max(ys1), conf))
    return lines, None


# ---------------------------------------------------------------- 对外接口
KIND_LABELS = {
    "rapidocr": "RapidOCR 本地模型（中英混排最准）",
    "winocr": "Windows 内置 OCR（轻量，需系统中文语言包）",
    "tesseract": "Tesseract（需安装 tesseract 与中文语言包）",
}


def available() -> str | None:
    """返回当前可用的后端标识；一个都没有时返回 None。"""
    if _rapidocr_module() is not None:
        return "rapidocr"
    if _winocr_ready():
        return "winocr"
    if _tesseract_ready():
        return "tesseract"
    return None


def hint() -> str:
    """没有可用后端时的中文安装指引。"""
    return (
        "没有可用的 OCR 引擎。任选其一：\n"
        "1) 设置页「可选引擎」里点 RapidOCR 那一行的安装（推荐，离线中英文），"
        "或 pip install rapidocr_onnxruntime\n"
        "2) Windows 10/11 安装「中文（简体）」OCR 语言包（设置 → 语言），"
        "然后 pip install winrt-runtime winrt-Windows.Media.Ocr "
        "winrt-Windows.Graphics.Imaging winrt-Windows.Storage "
        "winrt-Windows.Storage.Streams winrt-Windows.Globalization "
        "winrt-Windows.Foundation winrt-Windows.Foundation.Collections\n"
        "3) 安装 Tesseract 与 chi_sim 语言包，再 pip install pytesseract"
    )


def recognize(image, lang: str = "auto") -> tuple[list[Line], str, str | None]:
    """按优先级尝试后端，返回 (行, 实际后端, 错误)。"""
    errors: list[str] = []
    kind = available()
    order = [kind] if kind else []
    for extra in ("rapidocr", "winocr", "tesseract"):
        if extra not in order:
            order.append(extra)

    for name in order:
        if name is None:
            continue
        if name == "rapidocr" and _rapidocr_module() is None:
            continue
        if name == "winocr" and not _winocr_ready():
            continue
        if name == "tesseract" and not _tesseract_ready():
            continue
        handler = {"rapidocr": _rapidocr, "winocr": _winocr,
                   "tesseract": _tesseract}[name]
        lines, error = handler(image, lang)
        if error is None:
            return lines, name, None
        errors.append(f"{KIND_LABELS[name]}：{error}")
    return [], "", "；".join(errors) if errors else hint()
