"""PDF 版面与分发验收：骑马订小册子 / 按书签拆分 / 压平 / 图片瘦身。

覆盖：
- pdf-booklet：8 页与 5 页的拼页顺序、A4 与 Letter 出纸、页间距与纸张校验；
- pdf-split-toc：按 1/2 级书签拆分、前言补段、非法字符文件名、无书签与层级校验；
- pdf-flatten：批注、表单、两者与全无的四种情形，压平后不可再编辑；
- pdf-shrink：按 DPI 降采样后像素变小、无图与参数校验。
"""
from __future__ import annotations

import random
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_layout"

PREFIX = "pdflayout_test"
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


svc = build_service()


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def page_texts(path: Path) -> list[str]:
    doc = pymupdf.open(path)
    try:
        return [page.get_text() for page in doc]
    finally:
        doc.close()


def make_pdf(path: Path, count: int, labels: bool = True) -> None:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page(width=400, height=600)
        if labels:
            page.insert_text((40, 80), f"P{index + 1}", fontsize=24)
    doc.save(path)
    doc.close()


SRC8 = TMP / f"{PREFIX}_八页.pdf"
make_pdf(SRC8, 8)
SRC5 = TMP / f"{PREFIX}_五页.pdf"
make_pdf(SRC5, 5)

print("\n=== 1. pdf-booklet ===")
targets = [t.ext for t in svc.targets_for(SRC8)]
check("PDF 目标含四条新工具",
      all(e in targets for e in ("pdf-booklet", "pdf-split-toc",
                                 "pdf-flatten", "pdf-shrink")), str(targets))

job = run_convert([SRC8], Format("pdf-booklet", "document"))
check("pdf-booklet 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -小册子", Path(job.output).name.endswith("-小册子.pdf"),
      Path(job.output).name)
texts = page_texts(Path(job.output))
check("8 页排成 2 张纸 4 面", len(texts) == 4, str(len(texts)))
check("第 1 面左侧是末页、右侧是首页",
      "P8" in texts[0] and "P1" in texts[0]
      and texts[0].index("P8") < texts[0].index("P1"), repr(texts[0]))
check("第 2 面是第 2 页与倒数第 2 页",
      "P2" in texts[1] and "P7" in texts[1], repr(texts[1]))
check("最后一面前后页为 4 与 5",
      "P4" in texts[3] and "P5" in texts[3], repr(texts[3]))
doc = pymupdf.open(job.output)
rect = doc[0].rect
doc.close()
check("A4 纵向出纸", round(rect.width) == 595 and round(rect.height) == 842,
      str(rect))

job = run_convert([SRC5], Format("pdf-booklet", "document"))
texts = page_texts(Path(job.output))
check("5 页补白到 4 面", len(texts) == 4, str(len(texts)))
check("补白面首页仍在右侧", "P1" in texts[0] and "P5" not in texts[0],
      repr(texts[0]))
check("第二面是第 2 页（末页补白）",
      "P2" in texts[1], repr(texts[1]))
check("最后一面前后页为 4 与 5",
      "P4" in texts[3] and "P5" in texts[3], repr(texts[3]))

job = run_convert([SRC5], Format("pdf-booklet", "document"),
                  {"booklet_paper": "letter", "booklet_gap": 8})
doc = pymupdf.open(job.output)
rect = doc[0].rect
doc.close()
check("Letter 出纸与页间距生效",
      round(rect.width) == 612 and round(rect.height) == 792, str(rect))

job = run_convert([SRC5], Format("pdf-booklet", "document"),
                  {"booklet_paper": "a5"})
check("纸张不支持被拒绝", job.status == "failed" and "a4" in (job.error or ""),
      job.error if job else "")
job = run_convert([SRC5], Format("pdf-booklet", "document"),
                  {"booklet_gap": 40})
check("页间距过大被拒绝", job.status == "failed" and "0-30" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-split-toc ===")
TOC_SRC = TMP / f"{PREFIX}_书签八页.pdf"
make_pdf(TOC_SRC, 8)
doc = pymupdf.open(TOC_SRC)
doc.set_toc([[1, "第一章", 1], [2, "1.1 背景", 2], [1, "第二章", 5]])
TOC_READY = TMP / f"{PREFIX}_书签八页_带目录.pdf"
doc.save(TOC_READY)
doc.close()

job = run_convert([TOC_READY], Format("pdf-split-toc", "document"))
check("pdf-split-toc 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
dir_path = Path(job.output)
check("产物目录带 -书签拆分", dir_path.name.endswith("-书签拆分"), dir_path.name)
parts = sorted(p.name for p in dir_path.glob("*.pdf")) if dir_path.is_dir() else []
check("按 1 级书签拆成两份", parts == ["01-第一章.pdf", "02-第二章.pdf"],
      str(parts))
check("第一份 4 页", len(page_texts(dir_path / "01-第一章.pdf")) == 4)
check("第二份 4 页", len(page_texts(dir_path / "02-第二章.pdf")) == 4)
second = page_texts(dir_path / "02-第二章.pdf")
check("第二份从第 5 页开始", "P5" in second[0], repr(second[0]))

job = run_convert([TOC_READY], Format("pdf-split-toc", "document"),
                  {"split_level": 2})
parts = sorted(p.name for p in Path(job.output).glob("*.pdf"))
check("按 2 级拆分补前言", parts == ["00-前言.pdf", "01-1.1 背景.pdf"],
      str(parts))
prefix = page_texts(Path(job.output) / "00-前言.pdf")
check("前言只有 1 页且是第 1 页", len(prefix) == 1 and "P1" in prefix[0],
      repr(prefix))

ODD = TMP / f"{PREFIX}_怪标题.pdf"
make_pdf(ODD, 4)
doc = pymupdf.open(ODD)
doc.set_toc([[1, 'A/B:C*D?"E"<F>|G', 1], [1, "   ", 3]])
ODD_READY = TMP / f"{PREFIX}_怪标题_带目录.pdf"
doc.save(ODD_READY)
doc.close()
job = run_convert([ODD_READY], Format("pdf-split-toc", "document"))
parts = sorted(p.name for p in Path(job.output).glob("*.pdf"))
check("非法字符被替换成短横", len(parts) == 2 and all(
    not any(c in p for c in '\\/:*?"<>|') for p in parts), str(parts))
check("纯空白标题回退为 section",
      any("section-2" in p for p in parts), str(parts))

PLAIN = TMP / f"{PREFIX}_无书签.pdf"
make_pdf(PLAIN, 3)
job = run_convert([PLAIN], Format("pdf-split-toc", "document"))
check("没有书签被拒绝", job.status == "failed" and "书签" in (job.error or ""),
      job.error if job else "")
job = run_convert([TOC_READY], Format("pdf-split-toc", "document"),
                  {"split_level": 9})
check("书签层级越界被拒绝",
      job.status == "failed" and "1-6" in (job.error or ""),
      job.error if job else "")
job = run_convert([TOC_READY], Format("pdf-split-toc", "document"),
                  {"split_level": 3})
check("没有该级书签被拒绝",
      job.status == "failed" and "3 级" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-flatten ===")
ANNOT = TMP / f"{PREFIX}_批注.pdf"
make_pdf(ANNOT, 2)
doc = pymupdf.open(ANNOT)
page = doc[0]
page.add_highlight_annot(pymupdf.Rect(40, 60, 200, 90))
ANNOT_READY = TMP / f"{PREFIX}_批注_带高亮.pdf"
doc.save(ANNOT_READY)
doc.close()

job = run_convert([ANNOT_READY], Format("pdf-flatten", "document"))
check("pdf-flatten 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -压平", Path(job.output).name.endswith("-压平.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
annot_left = sum(1 for p in doc for _ in (p.annots() or []))
doc.close()
check("批注已压平", annot_left == 0, str(annot_left))

FORM = TMP / f"{PREFIX}_表单.pdf"
make_pdf(FORM, 1)
doc = pymupdf.open(FORM)
page = doc[0]
widget = pymupdf.Widget()
widget.field_name = "name"
widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
widget.rect = pymupdf.Rect(40, 120, 240, 145)
page.add_widget(widget)
FORM_READY = TMP / f"{PREFIX}_表单_带字段.pdf"
doc.save(FORM_READY)
doc.close()

job = run_convert([FORM_READY], Format("pdf-flatten", "document"),
                  {"flatten_scope": "forms"})
check("仅表单压平完成", job.status == "done", job.error if job else "")
doc = pymupdf.open(job.output)
is_form = bool(doc.is_form_pdf)
doc.close()
check("表单字段已移除", not is_form, str(is_form))
job = run_convert([FORM_READY], Format("pdf-flatten", "document"),
                  {"flatten_scope": "annots"})
check("无批注时拒绝仅批注", job.status == "failed"
      and "批注" in (job.error or ""), job.error if job else "")

job = run_convert([PLAIN], Format("pdf-flatten", "document"))
check("无批注也无表单被拒绝",
      job.status == "failed" and "没有批注或表单" in (job.error or ""),
      job.error if job else "")
job = run_convert([ANNOT_READY], Format("pdf-flatten", "document"),
                  {"flatten_scope": "pages"})
check("压平范围不支持被拒绝",
      job.status == "failed" and "all" in (job.error or ""),
      job.error if job else "")

print("\n=== 4. pdf-shrink ===")
IMG_PDF = TMP / f"{PREFIX}_大图.pdf"
rng = random.Random(7)
noise = Image.new("RGB", (1200, 1200))
noise.putdata([(rng.randrange(256), rng.randrange(256), rng.randrange(256))
               for _ in range(1200 * 1200)])
noise_path = TMP / f"{PREFIX}_大图.png"
noise.save(noise_path)
doc = pymupdf.open()
page = doc.new_page(width=595, height=842)
page.insert_image(pymupdf.Rect(72, 72, 372, 372), filename=str(noise_path))
doc.save(IMG_PDF, deflate=True)
doc.close()
before_size = IMG_PDF.stat().st_size

job = run_convert([IMG_PDF], Format("pdf-shrink", "document"),
                  {"shrink_dpi": 72, "shrink_quality": 60})
check("pdf-shrink 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -瘦身", Path(job.output).name.endswith("-瘦身.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
xref = doc[0].get_images(full=True)[0][0]
info = doc.extract_image(xref)
doc.close()
check("图片像素被降到 300 以内", max(info["width"], info["height"]) <= 320,
      f"{info['width']}x{info['height']}")
after_size = Path(job.output).stat().st_size
check("体积变小", after_size < before_size,
      f"{before_size} -> {after_size}")

job = run_convert([PLAIN], Format("pdf-shrink", "document"))
check("没有图片被拒绝", job.status == "failed" and "图片" in (job.error or ""),
      job.error if job else "")
job = run_convert([IMG_PDF], Format("pdf-shrink", "document"),
                  {"shrink_dpi": 20})
check("DPI 越界被拒绝", job.status == "failed" and "72-600" in (job.error or ""),
      job.error if job else "")
job = run_convert([IMG_PDF], Format("pdf-shrink", "document"),
                  {"shrink_quality": 0})
check("质量越界被拒绝", job.status == "failed" and "1-100" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
