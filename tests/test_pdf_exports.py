"""PDF 输出扩展验收：PDF → PPTX / XLSX / EPUB。

覆盖：
- 目标列表出现 pptx/xlsx/epub，EPUB 魔数可识别；
- PDF 逐页转 PPTX，页数、图片页和中文标题不乱码；
- PDF 表格页转 XLSX，表头/中文/数字落格；
- 无表格 PDF 转 XLSX 给出可读原因，不残留半成品；
- PDF 转 EPUB 的 mimetype、container、OPF、章节与图片结构合法。
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf as fitz  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from openpyxl import load_workbook  # noqa: E402
from PIL import Image, ImageDraw  # noqa: E402
from pptx import Presentation  # noqa: E402
from pptx.enum.shapes import MSO_SHAPE_TYPE  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402
from infrastructure.detector import HeaderDetector  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_exports"

PREFIX = "pdfexport_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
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


def run_convert(path: Path, target: str, preset: dict | None = None):
    jid = svc.convert([path], Format(target, DOCUMENT), preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def make_table_pdf(path: Path) -> None:
    """画一个带完整网格的 3×3 表格，并加一页内嵌图片。"""
    pic = TMP / f"{PREFIX}_dot.png"
    img = Image.new("RGB", (80, 50), "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle((8, 8, 72, 42), fill="#0f6e56")
    img.save(pic)

    doc = fitz.open()
    try:
        page = doc.new_page(width=600, height=400)
        xs = [50, 200, 350, 520]
        ys = [50, 110, 170, 230]
        for x in xs:
            page.draw_line((x, 50), (x, 230), width=1)
        for y in ys:
            page.draw_line((50, y), (520, y), width=1)
        rows = [["姓名", "城市", "数量"],
                ["张三", "天津", "3"],
                ["李四", "北京", "5"]]
        for r, row in enumerate(rows):
            for c, value in enumerate(row):
                page.insert_text(
                    (xs[c] + 8, ys[r] + 38), value,
                    fontsize=14, fontname="china-s",
                )
        page.insert_text((50, 280), "万象 OmniForm 表格页",
                         fontsize=18, fontname="china-s")

        page2 = doc.new_page(width=600, height=400)
        page2.insert_text((50, 60), "第二页", fontsize=20, fontname="china-s")
        page2.insert_image(fitz.Rect(50, 100, 250, 220), filename=str(pic))
        doc.set_metadata({"title": "万象表格样例", "author": "OmniForm"})
        doc.save(str(path))
    finally:
        doc.close()


def make_text_pdf(path: Path) -> None:
    doc = fitz.open()
    try:
        page = doc.new_page(width=400, height=260)
        page.insert_text((50, 80), "这是一页普通正文，没有表格。",
                         fontsize=16, fontname="china-s")
        doc.save(str(path))
    finally:
        doc.close()


svc = build_service()
pdf = TMP / f"{PREFIX}_表格.pdf"
make_table_pdf(pdf)

print("\n=== 1. 目标列表与 EPUB 探测 ===")
targets = [t.ext for t in svc.targets_for(pdf)]
check("PDF 可转 PPTX", "pptx" in targets, str(targets))
check("PDF 可转 XLSX", "xlsx" in targets, str(targets))
check("PDF 可转 EPUB", "epub" in targets, str(targets))

print("\n=== 2. PDF → PPTX ===")
job = run_convert(pdf, "pptx")
check("PPTX 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 .pptx", out is not None and out.suffix.lower() == ".pptx",
      str(out))
if out and out.is_file():
    prs = Presentation(str(out))
    check("幻灯片页数等于 PDF 页数", len(prs.slides) == 2,
          str(len(prs.slides)))
    pictures = [
        shape for slide in prs.slides for shape in slide.shapes
        if shape.shape_type == MSO_SHAPE_TYPE.PICTURE
    ]
    check("每页都有页面图像", len(pictures) == 2, str(len(pictures)))
    check("PPTX 文件非空", out.stat().st_size > 10000,
          str(out.stat().st_size))

print("\n=== 3. PDF → XLSX ===")
job = run_convert(pdf, "xlsx")
check("XLSX 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 .xlsx", out is not None and out.suffix.lower() == ".xlsx",
      str(out))
if out and out.is_file():
    wb = load_workbook(str(out))
    check("至少一个表格工作表", len(wb.sheetnames) >= 1, str(wb.sheetnames))
    ws = wb[wb.sheetnames[0]]
    values = [[cell.value for cell in row] for row in ws.iter_rows()]
    flat = [str(v) for row in values for v in row if v not in (None, "")]
    check("表头落格", "姓名" in flat and "城市" in flat and "数量" in flat,
          str(values[:3]))
    check("中文与数字落格", "张三" in flat and "天津" in flat and "3" in flat,
          str(values))

print("\n=== 4. 无表格 PDF → XLSX 可读失败 ===")
plain = TMP / f"{PREFIX}_普通正文.pdf"
make_text_pdf(plain)
job = run_convert(plain, "xlsx")
check("无表格任务失败", job is not None and job.status == "failed",
      str(job.status if job else "no job"))
if job:
    check("失败原因说明没有表格",
          bool(job.error and "没有识别到" in job.error and "OCR" in job.error),
          str(job.error))
    check("失败不残留 XLSX", job.output is None, str(job.output))

print("\n=== 5. PDF → EPUB ===")
job = run_convert(pdf, "epub")
check("EPUB 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 .epub", out is not None and out.suffix.lower() == ".epub",
      str(out))
if out and out.is_file():
    with zipfile.ZipFile(out) as zf:
        infos = zf.infolist()
        names = zf.namelist()
        check("mimetype 是第一条且不压缩",
              infos[0].filename == "mimetype"
              and infos[0].compress_type == zipfile.ZIP_STORED,
              str([(i.filename, i.compress_type) for i in infos[:3]]))
        check("mimetype 内容正确",
              zf.read("mimetype") == b"application/epub+zip")
        check("container 指向 OPF",
              "META-INF/container.xml" in names
              and "OEBPS/content.opf" in names,
              str(names))
        check("OPF 声明 EPUB 3 与标题",
              b'version="3.0"' in zf.read("OEBPS/content.opf")
              and "万象表格样例".encode() in zf.read("OEBPS/content.opf"),
              "opf title")
        chapter = zf.read("OEBPS/text/chapter.xhtml").decode("utf-8")
        check("章节保留中文表格内容",
              "姓名" in chapter and "张三" in chapter and "天津" in chapter,
              chapter[:200])
        image_names = [n for n in names if n.startswith("OEBPS/images/")]
        check("章节图片被打包", bool(image_names), str(names))
        check("章节 XHTML 合法声明",
              chapter.lstrip().startswith("<?xml")
              and 'xmlns="http://www.w3.org/1999/xhtml"' in chapter,
              chapter[:160])
        from lxml import etree
        xml_ok = True
        for name in ("META-INF/container.xml", "OEBPS/content.opf",
                     "OEBPS/nav.xhtml", "OEBPS/toc.ncx",
                     "OEBPS/text/chapter.xhtml"):
            try:
                etree.fromstring(zf.read(name))
            except Exception as exc:
                xml_ok = False
                print(f"    XML 解析失败 {name}: {exc}")
        check("EPUB 内 XML 均可解析", xml_ok)

    renamed = TMP / f"{PREFIX}_改名.dat"
    shutil.copy2(out, renamed)
    detected = HeaderDetector().detect(renamed)
    check("EPUB 改扩展名仍按魔数识别", detected.ext == "epub",
          str(detected))

print(f"\n结果：{passed} 通过，{failed} 失败")
shutil.rmtree(TMP, ignore_errors=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)
sys.exit(1 if failed else 0)
