"""批次 66 验收：扫描 PDF OCR（可搜索 PDF / 文本 / 单图识别）。

覆盖：
- 纯图片扫描页 → pdf-ocr 后文字层可提取、可搜索，图片仍保留（外观不变）；
- 已有文字层的 PDF 默认跳过并明确拒绝，ocr_min_chars=0 时强制重做；
- pdf-ocr-text 产出 .txt，内容含关键中文词；image-ocr 单图出文本；
- 页码范围只识别指定页；越界页码明确报错；
- 参数校验：DPI / 阈值越界、语言非法、非整数；
- 没有可用后端时给出中文安装指引（模拟后端全部缺失）；
- OCR 结果为空（纯白页）时如实失败，不产出空文件。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf as fitz  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, IMAGE, Format  # noqa: E402
from infrastructure.engines import ocr as ocr_mod  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_ocr"

PREFIX = "ocrtest"

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


svc = build_service()
PDF_OCR = Format("pdf-ocr", DOCUMENT)
PDF_OCR_TXT = Format("pdf-ocr-text", DOCUMENT)
IMG_OCR = Format("image-ocr", IMAGE)
backend = ocr_mod.available()
print(f"\n当前 OCR 后端：{backend}（{ocr_mod.KIND_LABELS.get(backend, '无')}）")
if backend is None:
    print("  没有可用后端，仅验证「安装指引」分支")
else:
    assert backend, "后端缺失"


def run_convert(sources, target, preset=None):
    jid = svc.convert([Path(p) for p in sources], target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


FONT = DocumentEngine._cjk_font_path()
LINES = [
    "万象 OmniForm 扫描识别测试",
    "本页用于验证扫描件的文字层还原。",
    "第三行：数字 20261221 与英文 OmniForm。",
]


def make_scan_image(path: Path, lines=LINES, blank: bool = False) -> Path:
    img = Image.new("RGB", (1240, 1754), (252, 251, 248))
    if not blank:
        draw = ImageDraw.Draw(img)
        y = 180
        for i, line in enumerate(lines):
            font = ImageFont.truetype(str(FONT), 56 if i == 0 else 42)
            draw.text((110, y), line, font=font, fill=(25, 25, 25))
            y += 110 if i == 0 else 90
    img.save(path)
    return path


def make_scan_pdf(path: Path, image: Path, pages: int = 1) -> Path:
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(0, 0, 595, 842), filename=str(image))
    doc.save(str(path))
    doc.close()
    return path


def page_text(path: Path) -> str:
    doc = fitz.open(str(path))
    try:
        return "".join(p.get_text() for p in doc)
    finally:
        doc.close()


scan_img = make_scan_image(TMP / f"{PREFIX}_扫描页.png")
scan_pdf = make_scan_pdf(TMP / f"{PREFIX}_扫描件.pdf", scan_img, pages=2)
blank_img = make_scan_image(TMP / f"{PREFIX}_空白.png", blank=True)
blank_pdf = make_scan_pdf(TMP / f"{PREFIX}_空白.pdf", blank_img)

if backend is None:
    job = run_convert([scan_pdf], PDF_OCR, {})
    check("无后端时明确失败", job.status != "done", job.status)
    check("给出安装指引", "rapidocr" in (job.error or "")
          or "Tesseract" in (job.error or ""), job.error)
    print(f"\n结果：{passed} 通过，{failed} 失败")
    sys.exit(1 if failed else 0)

print("\n=== 1. 扫描页加不可见文字层 ===")
job = run_convert([scan_pdf], PDF_OCR, {"ocr_dpi": 200})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    text = page_text(job.output)
    check("文字层可提取到中文", "万象" in text and "扫描" in text,
          text[:80])
    check("可搜索关键词",
          any(fitz.open(str(job.output))[0].search_for("文字层")),
          "search_for 无命中")
    doc = fitz.open(str(job.output))
    try:
        check("页数保持 2 页", doc.page_count == 2, str(doc.page_count))
        check("原图仍在（外观不变）", len(doc[0].get_images(full=True)) >= 1,
              str(len(doc[0].get_images(full=True))))
    finally:
        doc.close()
    job.output.unlink(missing_ok=True)

print("\n=== 2. 已有文字层默认跳过 ===")
text_pdf = TMP / f"{PREFIX}_有文字.pdf"
doc = fitz.open()
page = doc.new_page()
page.insert_text(
    (60, 100),
    "这是一份已经有文字层的 PDF，不需要再做 OCR 识别，直接提取文本即可。",
    fontsize=11,
)
doc.save(str(text_pdf))
doc.close()
job = run_convert([text_pdf], PDF_OCR, {})
check("被拒绝", job.status != "done", job.status)
check("说明已含文字层", "已含文字层" in (job.error or ""), job.error)
check("提示改阈值或提取文本",
      "跳过阈值" in (job.error or "") and "提取文本" in (job.error or ""),
      job.error)

print("\n=== 3. 阈值 0 强制重做 + 页码范围 ===")
job = run_convert([text_pdf], PDF_OCR, {"ocr_min_chars": 0, "ocr_pages": "1"})
ok = job.status == "done"
check("强制重做完成", ok, f"{job.status} | {job.error}")
if ok:
    job.output.unlink(missing_ok=True)

print("\n=== 4. OCR 出文本 ===")
job = run_convert([scan_pdf], PDF_OCR_TXT, {"ocr_pages": "1"})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    body = job.output.read_text(encoding="utf-8")
    check("文本含关键中文", "万象" in body and "文字层" in body, body[:60])
    check("只识别了第 1 页（不重复两页内容）",
          body.count("万象") == 1, str(body.count("万象")))
    job.output.unlink(missing_ok=True)

print("\n=== 5. 单图识别 ===")
job = run_convert([scan_img], IMG_OCR, {})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    body = job.output.read_text(encoding="utf-8")
    check("文本含 OmniForm", "OmniForm" in body, body[:60])
    check("产物后缀为 txt", job.output.suffix == ".txt", job.output.suffix)
    job.output.unlink(missing_ok=True)

print("\n=== 6. 空白图无文字 → 如实失败 ===")
job = run_convert([blank_img], IMG_OCR, {})
check("失败", job.status != "done", job.status)
check("说明没识别到文字", "没有识别到文字" in (job.error or ""), job.error)

print("\n=== 7. 参数校验 ===")
cases = [
    ({"ocr_dpi": 50}, "识别 DPI"),
    ({"ocr_dpi": 900}, "识别 DPI"),
    ({"ocr_dpi": "abc"}, "识别 DPI"),
    ({"ocr_min_chars": -1}, "跳过阈值"),
    ({"ocr_min_chars": 20000}, "跳过阈值"),
    ({"ocr_lang": "fr"}, "识别语言"),
    ({"ocr_pages": "99"}, "页码"),
]
for preset, word in cases:
    job = run_convert([scan_pdf], PDF_OCR, preset)
    check(f"{preset} 被拒",
          job.status != "done" and word in (job.error or ""),
          f"{job.status} | {job.error}")

print("\n=== 8. 后端全缺 → 安装指引 ===")
saved = (ocr_mod._rapidocr_module, ocr_mod._winocr_ready,
         ocr_mod._tesseract_ready)
ocr_mod._rapidocr_module = lambda: None
ocr_mod._winocr_ready = lambda: False
ocr_mod._tesseract_ready = lambda: False
try:
    job = run_convert([scan_pdf], PDF_OCR, {})
    check("失败", job.status != "done", job.status)
    err = job.error or ""
    check("指引含 rapidocr 安装命令", "pip install rapidocr_onnxruntime" in err,
          err[:120])
    check("指引含 Windows OCR 方案", "Windows 10/11" in err, err[:120])
    check("指引含 Tesseract 方案", "Tesseract" in err, err[:120])
finally:
    (ocr_mod._rapidocr_module, ocr_mod._winocr_ready,
     ocr_mod._tesseract_ready) = saved

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
