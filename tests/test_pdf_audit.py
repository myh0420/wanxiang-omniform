"""PDF 审校验收：还原裁边 / 页码标签 / 链接清单。

覆盖：
- pdf-cropbox-reset：CropBox 回到 MediaBox、本来没裁时报错、旋转页保留旋转；
- pdf-page-labels：前置页罗马数字、起始物理页与起始页码、前缀、样式与参数校验；
- pdf-link-report：书签、内部跳转、外部网址、命名目标写进 CSV，空清单报错。
"""
from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_audit"

PREFIX = "pdfaudit_test"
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


def make_pdf(path: Path, count: int, width: float = 500, height: float = 700) -> None:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page(width=width, height=height)
        page.insert_text((60, 90), f"P{index + 1}", fontsize=20)
    doc.save(path)
    doc.close()


CROPPED = TMP / f"{PREFIX}_裁过.pdf"
doc = pymupdf.open()
for index in range(4):
    page = doc.new_page(width=500, height=700)
    page.insert_text((60, 90), f"P{index + 1}", fontsize=20)
    if index in (0, 2):
        page.set_cropbox(pymupdf.Rect(40, 40, 460, 660))
doc.save(CROPPED)
doc.close()

print("\n=== 1. pdf-cropbox-reset ===")
targets = [t.ext for t in svc.targets_for(CROPPED)]
check("PDF 目标含三个审校工具",
      all(e in targets for e in ("pdf-cropbox-reset", "pdf-page-labels",
                                 "pdf-link-report")), str(targets))

job = run_convert([CROPPED], Format("pdf-cropbox-reset", "document"))
check("pdf-cropbox-reset 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
restored_path = Path(job.output) if job and job.output else None
check("产物名带 -还原裁边",
      bool(restored_path) and restored_path.name.endswith("-还原裁边.pdf"),
      restored_path.name if restored_path else "")
if restored_path and restored_path.is_file():
    doc = pymupdf.open(restored_path)
    same = all(
        abs(page.cropbox.x0 - page.mediabox.x0) < 0.01
        and abs(page.cropbox.y1 - page.mediabox.y1) < 0.01
        for page in doc
    )
    size = (round(doc[0].rect.width), round(doc[0].rect.height))
    text_ok = "P1" in doc[0].get_text()
    doc.close()
    check("所有页面 CropBox 等于 MediaBox", same, "")
    check("还原后页面回到原始尺寸", size == (500, 700), str(size))
    check("还原后文字仍在", text_ok, "")

job = run_convert([restored_path], Format("pdf-cropbox-reset", "document"))
check("对已还原文件再跑会提示无需还原",
      job.status == "failed" and "无需还原" in (job.error or ""),
      job.error if job else "")

ROT = TMP / f"{PREFIX}_旋转裁边.pdf"
doc = pymupdf.open()
page = doc.new_page(width=500, height=700)
page.insert_text((60, 90), "ROT", fontsize=18)
page.set_cropbox(pymupdf.Rect(40, 40, 460, 660))
page.set_rotation(90)
doc.save(ROT)
doc.close()
job = run_convert([ROT], Format("pdf-cropbox-reset", "document"))
check("旋转页还原裁边完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    rot = doc[0].rotation
    size = (round(doc[0].rect.width), round(doc[0].rect.height))
    doc.close()
    check("旋转页保留 90 度", rot == 90, str(rot))
    check("旋转页显示尺寸按旋转后的 MediaBox",
          size == (700, 500), str(size))

print("\n=== 2. pdf-page-labels ===")
FIVE = TMP / f"{PREFIX}_五页.pdf"
make_pdf(FIVE, 5)

job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_starts_at": 3})
check("pdf-page-labels 完成", job.status == "done", job.error if job else "")
labels_path = Path(job.output) if job.output else None
check("产物名带 -页码标签",
      bool(labels_path) and labels_path.name.endswith("-页码标签.pdf"),
      labels_path.name if labels_path else "")
if labels_path and labels_path.is_file():
    doc = pymupdf.open(labels_path)
    labels = [page.get_label() for page in doc]
    doc.close()
    check("前置两页用罗马数字", labels[:2] == ["i", "ii"], str(labels))
    check("正文从 1 开始编号", labels[2:] == ["1", "2", "3"], str(labels))

job2 = run_convert([FIVE], Format("pdf-page-labels", "document"),
                   {"label_starts_at": 1, "label_start": 11,
                    "label_prefix": "A-"})
check("同一文件再写一套标签也能完成", job2.status == "done",
      job2.error if job2 else "")
if job2.status == "done":
    doc = pymupdf.open(Path(job2.output))
    labels = [page.get_label() for page in doc]
    doc.close()
    check("前缀与起始页码生效",
          labels == ["A-11", "A-12", "A-13", "A-14", "A-15"], str(labels))

job3 = run_convert([FIVE], Format("pdf-page-labels", "document"),
                   {"label_starts_at": 2, "label_start": 1,
                    "label_style": "roman-upper", "label_front": "none"})
check("大写罗马样式可写", job3.status == "done", job3.error if job3 else "")
if job3.status == "done":
    doc = pymupdf.open(Path(job3.output))
    labels = [page.get_label() for page in doc]
    doc.close()
    check("前置页不编号时保持原标签",
          labels[:1] == [""], str(labels))
    check("大写罗马编号正确",
          labels[1:] == ["I", "II", "III", "IV"], str(labels))

job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_style": "chinese"})
check("未知样式被拒绝",
      job.status == "failed" and "decimal" in (job.error or ""),
      job.error if job else "")
job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_starts_at": 9})
check("起始页越界被拒绝",
      job.status == "failed" and "1-5" in (job.error or ""),
      job.error if job else "")
job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_start": 0})
check("起始页码 0 被拒绝",
      job.status == "failed" and "1-99999" in (job.error or ""),
      job.error if job else "")
job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_front": "arabic"})
check("前置页编号方式非法被拒绝",
      job.status == "failed" and "roman" in (job.error or ""),
      job.error if job else "")
job = run_convert([FIVE], Format("pdf-page-labels", "document"),
                  {"label_starts_at": 1, "label_prefix": "X" * 40})
check("过长前缀被拒绝",
      job.status == "failed" and "32" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-link-report ===")
LINKS = TMP / f"{PREFIX}_带链接.pdf"
doc = pymupdf.open()
for index in range(4):
    page = doc.new_page(width=500, height=700)
    page.insert_text((60, 90), f"L{index + 1}", fontsize=18)
doc[0].insert_link({"kind": pymupdf.LINK_GOTO,
                    "from": pymupdf.Rect(40, 100, 200, 130),
                    "page": 2, "to": pymupdf.Point(0, 0)})
doc[1].insert_link({"kind": pymupdf.LINK_URI,
                    "from": pymupdf.Rect(40, 140, 260, 170),
                    "uri": "https://example.com/omniform"})
doc.set_toc([[1, "第一章 开始", 1], [2, "第一节 细节", 3]])
doc.save(LINKS)
doc.close()

job = run_convert([LINKS], Format("pdf-link-report", "document"))
check("pdf-link-report 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
report = Path(job.output) if job and job.output else None
check("产物为 CSV 且名带 -链接清单",
      bool(report) and report.suffix == ".csv"
      and report.name.endswith("-链接清单.csv"),
      report.name if report else "")
if report and report.is_file():
    with report.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    header, body = rows[0], rows[1:]
    check("表头字段齐全",
          header[:6] == ["类型", "页", "序号", "内容", "目标页", "目标页码标签"],
          str(header))
    bookmark_rows = [r for r in body if r[0] == "书签"]
    check("两条书签都导出", len(bookmark_rows) == 2, str(bookmark_rows))
    check("书签标题与层级正确",
          [r[2] for r in bookmark_rows] == ["1", "2"]
          and bookmark_rows[0][3] == "第一章 开始", str(bookmark_rows))
    goto_rows = [r for r in body if r[0] == "内部跳转"]
    check("内部跳转目标页为 1 基", bool(goto_rows) and goto_rows[0][4] == "3",
          str(goto_rows))
    uri_rows = [r for r in body if r[0] == "外部网址"]
    check("外部网址记录 URI",
          bool(uri_rows) and uri_rows[0][6] == "https://example.com/omniform",
          str(uri_rows))
    check("链接矩形有坐标", bool(uri_rows) and uri_rows[0][7] != "", str(uri_rows))

PLAIN = TMP / f"{PREFIX}_干净.pdf"
make_pdf(PLAIN, 2)
job = run_convert([PLAIN], Format("pdf-link-report", "document"))
check("没有链接时明确报错",
      job.status == "failed" and "没有书签" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
