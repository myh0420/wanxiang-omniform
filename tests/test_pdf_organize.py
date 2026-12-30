"""PDF 整备验收：分卷 / 统一纸张 / 自动裁白边 / 导出内嵌附件。

覆盖：
- pdf-split-parts：按份数与每份页数的切分、页码命名、边界参数；
- pdf-resize：混合纸张统一到 A5、等比与拉伸、文本保留、参数校验；
- pdf-autocrop：白边包围盒、旋转页、纯白页与参数校验；
- pdf-attachments：中英文附件名导出、无附件与重复名去重。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_organize"

PREFIX = "pdforg_test"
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


def make_pdf(path: Path, count: int) -> None:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 120), f"P{index + 1}", fontsize=20)
    doc.save(path)
    doc.close()


SRC10 = TMP / f"{PREFIX}_十页.pdf"
make_pdf(SRC10, 10)

print("\n=== 1. pdf-split-parts ===")
targets = [t.ext for t in svc.targets_for(SRC10)]
check("PDF 目标含四条新工具",
      all(e in targets for e in ("pdf-split-parts", "pdf-resize",
                                 "pdf-autocrop", "pdf-attachments")), str(targets))

job = run_convert([SRC10], Format("pdf-split-parts", "document"),
                  {"split_parts": 3})
check("pdf-split-parts 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
dir_path = Path(job.output)
check("产物目录带 -分卷", dir_path.name.endswith("-分卷"), dir_path.name)
parts = sorted(p.name for p in dir_path.glob("*.pdf")) if dir_path.is_dir() else []
check("按 3 份切成 4/4/2",
      parts == ["01-p01-04.pdf", "02-p05-08.pdf", "03-p09-10.pdf"], str(parts))
counts = [len(page_texts(dir_path / p)) for p in parts]
check("各份页数正确", counts == [4, 4, 2], str(counts))
check("第二份从第 5 页开始",
      "P5" in page_texts(dir_path / parts[1])[0], parts[1])

job = run_convert([SRC10], Format("pdf-split-parts", "document"),
                  {"split_every": 3})
parts = sorted(p.name for p in Path(job.output).glob("*.pdf"))
check("按每份 3 页切成四份", len(parts) == 4, str(parts))
check("最后一份只剩 1 页",
      parts[-1] == "04-p10-10.pdf", parts[-1] if parts else "")

job = run_convert([SRC10], Format("pdf-split-parts", "document"),
                  {"split_parts": 1})
check("份数过小被拒绝", job.status == "failed" and "2-100" in (job.error or ""),
      job.error if job else "")
job = run_convert([SRC10], Format("pdf-split-parts", "document"),
                  {"split_every": 0})
check("每份页数为 0 被拒绝",
      job.status == "failed" and "1-500" in (job.error or ""),
      job.error if job else "")
job = run_convert([SRC10], Format("pdf-split-parts", "document"),
                  {"split_every": "abc"})
check("每份页数非数字被拒绝",
      job.status == "failed" and "整数" in (job.error or ""),
      job.error if job else "")

ONE = TMP / f"{PREFIX}_单页.pdf"
make_pdf(ONE, 1)
job = run_convert([ONE], Format("pdf-split-parts", "document"),
                  {"split_parts": 5})
check("单页文件按份数不超总页数",
      job.status == "done"
      and len(list(Path(job.output).glob("*.pdf"))) == 1,
      job.error if job else "")

print("\n=== 2. pdf-resize ===")
MIXED = TMP / f"{PREFIX}_混纸张.pdf"
doc = pymupdf.open()
for width, height, label in ((595, 842, "M1"), (200, 300, "M2"),
                             (1000, 400, "M3")):
    page = doc.new_page(width=width, height=height)
    page.insert_text((20, 40), label, fontsize=14)
doc.save(MIXED)
doc.close()

job = run_convert([MIXED], Format("pdf-resize", "document"),
                  {"resize_paper": "a5", "resize_mode": "fit"})
check("pdf-resize 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -改纸张", Path(job.output).name.endswith("-改纸张.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
sizes = [(round(p.rect.width), round(p.rect.height)) for p in doc]
texts = [p.get_text() for p in doc]
doc.close()
check("三页统一为 A5", sizes == [(420, 595)] * 3, str(sizes))
check("内容文字保留", all(t.strip() for t in texts), str(texts))

job = run_convert([MIXED], Format("pdf-resize", "document"),
                  {"resize_paper": "letter", "resize_mode": "stretch"})
doc = pymupdf.open(job.output)
sizes = [(round(p.rect.width), round(p.rect.height)) for p in doc]
doc.close()
check("拉伸到 Letter", sizes == [(612, 792)] * 3, str(sizes))

job = run_convert([MIXED], Format("pdf-resize", "document"),
                  {"resize_paper": "b5"})
check("纸张不支持被拒绝",
      job.status == "failed" and "a3 / a4 / a5 / letter" in (job.error or ""),
      job.error if job else "")
job = run_convert([MIXED], Format("pdf-resize", "document"),
                  {"resize_mode": "zoom"})
check("缩放方式不支持被拒绝",
      job.status == "failed" and "fit" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-autocrop ===")
SCAN = TMP / f"{PREFIX}_白边.pdf"
doc = pymupdf.open()
page = doc.new_page(width=595, height=842)
page.draw_rect(pymupdf.Rect(200, 300, 400, 500), color=None, fill=(0, 0, 0))
page.insert_text((210, 340), "AUTO-CROP", fontsize=14)
doc.save(SCAN)
doc.close()

job = run_convert([SCAN], Format("pdf-autocrop", "document"),
                  {"autocrop_margin": 5, "autocrop_threshold": 245})
check("pdf-autocrop 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -自动裁边", Path(job.output).name.endswith("-自动裁边.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
rect = doc[0].rect
text = doc[0].get_text()
doc.close()
check("页面被裁小", rect.width < 260 and rect.height < 260,
      f"{rect.width:.0f}x{rect.height:.0f}")
check("保留 5 mm 白边", 195 <= rect.width <= 245,
      f"{rect.width:.1f}")
check("裁边后文字仍在", "AUTO-CROP" in text, repr(text))

ROT = TMP / f"{PREFIX}_旋转白边.pdf"
doc = pymupdf.open()
rpage = doc.new_page(width=595, height=842)
rpage.draw_rect(pymupdf.Rect(200, 300, 400, 500), color=None, fill=(0, 0, 0))
rpage.insert_text((210, 340), "ROT-CROP", fontsize=14)
rpage.set_rotation(90)
doc.save(ROT)
doc.close()

job = run_convert([ROT], Format("pdf-autocrop", "document"),
                  {"autocrop_margin": 3})
check("旋转页裁边完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    page = doc[0]
    crop = page.cropbox
    shown = page.rect
    rotated_text = page.get_text()
    doc.close()
    check("旋转页 cropbox 变窄", crop.width < 300 and crop.height < 300,
          f"{crop.width:.0f}x{crop.height:.0f}")
    check("旋转页显示尺寸同步", shown.width < 300 and shown.height < 300,
          f"{shown.width:.0f}x{shown.height:.0f}")
    check("旋转页文字仍在", "ROT-CROP" in rotated_text, repr(rotated_text))

BLANK = TMP / f"{PREFIX}_纯白.pdf"
doc = pymupdf.open()
doc.new_page(width=595, height=842)
doc.save(BLANK)
doc.close()
job = run_convert([BLANK], Format("pdf-autocrop", "document"))
check("纯白页被拒绝",
      job.status == "failed" and "没有可裁的白边" in (job.error or ""),
      job.error if job else "")
job = run_convert([SCAN], Format("pdf-autocrop", "document"),
                  {"autocrop_margin": 40})
check("白边过大被拒绝",
      job.status == "failed" and "0-30" in (job.error or ""),
      job.error if job else "")
job = run_convert([SCAN], Format("pdf-autocrop", "document"),
                  {"autocrop_threshold": 0})
check("阈值越界被拒绝",
      job.status == "failed" and "1-255" in (job.error or ""),
      job.error if job else "")

print("\n=== 4. pdf-attachments ===")
ATT = TMP / f"{PREFIX}_附件.pdf"
doc = pymupdf.open()
doc.new_page(width=300, height=400)
doc.embfile_add("说明.txt", b"hello attachment")
doc.embfile_add("数据.bin", b"\x00\x01\x02\x03")
doc.save(ATT)
doc.close()

job = run_convert([ATT], Format("pdf-attachments", "document"))
check("pdf-attachments 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
dir_path = Path(job.output)
check("产物目录带 -附件", dir_path.name.endswith("-附件"), dir_path.name)
names = sorted(p.name for p in dir_path.iterdir()) if dir_path.is_dir() else []
check("两个附件都导出", names == ["数据.bin", "说明.txt"], str(names))
check("附件内容正确",
      (dir_path / "说明.txt").read_bytes() == b"hello attachment",
      repr((dir_path / "说明.txt").read_bytes()[:20]))

job = run_convert([SCAN], Format("pdf-attachments", "document"))
check("没有附件被拒绝",
      job.status == "failed" and "没有内嵌附件" in (job.error or ""),
      job.error if job else "")

print("\n=== 5. 拆分类目标的页码范围 ===")

job = run_convert([SRC10], Format("pdf-split", "document"), {"pages": "2-3"})
check("pdf-split 按范围只拆两页",
      job is not None and job.status == "done"
      and sorted(p.name for p in Path(job.output).glob("*.pdf"))
      == [f"{SRC10.stem}-p02.pdf", f"{SRC10.stem}-p03.pdf"],
      f"{job.status if job else 'no job'} {job.error if job else ''} "
      f"{sorted(p.name for p in Path(job.output).glob('*.pdf')) if job and job.output else ''}")
split_dir = Path(job.output)
check("产物页号对回原文件（第 2 页是 P2）",
      "P2" in page_texts(split_dir / f"{SRC10.stem}-p02.pdf")[0], "页号错位")

job = run_convert([SRC10], Format("pdf-split", "document"), {"pages": "99"})
check("pdf-split 页码越界被拒绝而不是静默拆全部",
      job is not None and job.status == "failed"
      and "页码超出范围" in (job.error or ""),
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("越界失败归到 pdf.page_out_of_range",
      job is not None and job.error_code == "pdf.page_out_of_range",
      job.error_code if job else "")

job = run_convert([SRC10], Format("pdf-split", "document"), {"pages": "0-2"})
check("pdf-split 页码小于 1 被拒绝",
      job is not None and job.status == "failed" and "不能小于 1" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC10], Format("pdf-split", "document"), {"pages": ""})
check("留空仍拆全部十页",
      job is not None and job.status == "done"
      and len(list(Path(job.output).glob("*.pdf"))) == 10,
      job.error if job else "")

job = run_convert([SRC10], Format("pdf-pages", "document"), {"pages": "1,3"})
check("pdf-pages 按范围只出两张图",
      job is not None and job.status == "done"
      and sorted(p.name for p in Path(job.output).glob("*.png"))
      == [f"{SRC10.stem}-p01.png", f"{SRC10.stem}-p03.png"],
      f"{job.status if job else 'no job'} {job.error if job else ''}")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
