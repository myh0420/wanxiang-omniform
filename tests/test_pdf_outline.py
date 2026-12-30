"""PDF 书签工作台验收：书签导出 / 书签回填 / 书签移植。

覆盖：
- pdf-outline-export：CSV 表头与层级、JSON 结构、无书签报错、非法格式报错；
- pdf-outline-import：CSV/JSON 回填、导出→改→回填闭环、已有书签需覆盖开关、
  跳级/首条非 1 级/页码越界/缺列/空表的报错；
- pdf-bookmark-copy：把母版书签搬到目标、越界页码夹到末页、目标已有书签
  默认拒绝、源无书签报错、源文件数量校验。
"""
from __future__ import annotations

import csv
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_outline"

PREFIX = "pdfoutline_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for leftover in OUT.glob(f"{PREFIX}*"):
    if leftover.is_dir():
        shutil.rmtree(leftover, ignore_errors=True)
    else:
        leftover.unlink(missing_ok=True)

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
    job_id = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(job_id)


def make_pdf(path: Path, pages: int = 4, toc=None):
    doc = pymupdf.open()
    for index in range(pages):
        doc.new_page(width=500, height=700).insert_text(
            (50, 80), f"第 {index + 1} 页", fontsize=14, fontname="china-s")
    if toc:
        doc.set_toc(toc)
    doc.save(path)
    doc.close()


print("\n=== 1. pdf-outline-export ===")
SRC = TMP / f"{PREFIX}_书稿.pdf"
make_pdf(SRC, 4, [[1, "第一章 总则", 1], [2, "1.1 适用范围", 2],
                  [1, "第二章 职责", 3]])

targets = [t.ext for t in svc.targets_for(SRC)]
check("PDF 目标含三个书签工具",
      all(ext in targets for ext in ("pdf-outline-export", "pdf-outline-import",
                                     "pdf-bookmark-copy")),
      str(targets[-6:]))

job = run_convert([SRC], Format("pdf-outline-export", "document"))
check("pdf-outline-export CSV 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
csv_path = Path(job.output) if job and job.output else None
check("产物名带 -书签清单",
      bool(csv_path) and csv_path.name.endswith("-书签清单.csv"),
      csv_path.name if csv_path else "")
if csv_path and csv_path.is_file():
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    check("CSV 表头为 层级/标题/页码", rows and rows[0] == ["层级", "标题", "页码"],
          str(rows[:1]))
    check("CSV 导出三条书签", len(rows) - 1 == 3, str(len(rows) - 1))
    check("CSV 保留层级", [row[0] for row in rows[1:]] == ["1", "2", "1"],
          str([row[0] for row in rows[1:]]))
    check("CSV 页码正确", [row[2] for row in rows[1:]] == ["1", "2", "3"],
          str([row[2] for row in rows[1:]]))

job = run_convert([SRC], Format("pdf-outline-export", "document"),
                  {"outline_format": "json"})
check("pdf-outline-export JSON 完成", job.status == "done",
      job.error if job else "")
json_path = Path(job.output) if job.status == "done" else None
if json_path and json_path.is_file():
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 记录页数与条数",
          payload.get("page_count") == 4 and payload.get("outline_count") == 3,
          str(payload)[:120])
    check("JSON 条目结构", (payload.get("items") or [{}])[0] == {
        "level": 1, "title": "第一章 总则", "page": 1},
        str((payload.get("items") or [{}])[0]))

PLAIN = TMP / f"{PREFIX}_无书签.pdf"
make_pdf(PLAIN, 4)
job = run_convert([PLAIN], Format("pdf-outline-export", "document"))
check("没有书签时明确报错",
      job.status == "failed" and "没有书签" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC], Format("pdf-outline-export", "document"),
                  {"outline_format": "xml"})
check("非法格式报错",
      job.status == "failed" and "csv / json" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-outline-import ===")
TABLE = TMP / f"{PREFIX}_书签表.csv"
with TABLE.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["层级", "标题", "页码"])
    writer.writerow([1, "一、项目背景", 1])
    writer.writerow([2, "1.1 立项依据", 2])
    writer.writerow([1, "二、实施计划", 4])

job = run_convert([PLAIN, TABLE], Format("pdf-outline-import", "document"))
check("pdf-outline-import 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
filled = Path(job.output) if job and job.output else None
check("产物名带 -书签回填",
      bool(filled) and filled.name.endswith("-书签回填.pdf"),
      filled.name if filled else "")
if filled and filled.is_file():
    doc = pymupdf.open(filled)
    toc = doc.get_toc(simple=True)
    doc.close()
    check("三条书签写入", len(toc) == 3, str(toc))
    check("层级与标题正确", toc[1][:2] == [2, "1.1 立项依据"], str(toc))

job = run_convert([SRC, TABLE], Format("pdf-outline-import", "document"))
check("已有书签时默认拒绝",
      job.status == "failed" and "outline-overwrite" in (job.error or ""),
      job.error if job else "")

job = run_convert([SRC, TABLE], Format("pdf-outline-import", "document"),
                  {"outline_overwrite": True})
check("勾选覆盖后可替换", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    toc = doc.get_toc(simple=True)
    doc.close()
    check("旧书签被替换", [item[1] for item in toc] == [
        "一、项目背景", "1.1 立项依据", "二、实施计划"], str(toc))

ROUND = TMP / f"{PREFIX}_往返.csv"
job = run_convert([SRC], Format("pdf-outline-export", "document"))
if job.status == "done":
    shutil.copyfile(job.output, ROUND)
    with ROUND.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    rows[1][1] = "第一章 总则（修订）"
    with ROUND.open("w", encoding="utf-8-sig", newline="") as handle:
        csv.writer(handle).writerows(rows)
job = run_convert([SRC, ROUND], Format("pdf-outline-import", "document"),
                  {"outline_overwrite": True})
check("导出→改标题→回填闭环", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    titles = [item[1] for item in doc.get_toc(simple=True)]
    doc.close()
    check("修改后的标题生效", titles[0] == "第一章 总则（修订）", str(titles))

JUMP = TMP / f"{PREFIX}_跳级.csv"
with JUMP.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["层级", "标题", "页码"])
    writer.writerow([1, "甲", 1])
    writer.writerow([3, "丙", 2])
job = run_convert([PLAIN, JUMP], Format("pdf-outline-import", "document"))
check("层级跳级时报错",
      job.status == "failed" and "逐级加深" in (job.error or ""),
      job.error if job else "")

FIRST = TMP / f"{PREFIX}_首条非一级.csv"
with FIRST.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["层级", "标题", "页码"])
    writer.writerow([2, "子项", 1])
job = run_convert([PLAIN, FIRST], Format("pdf-outline-import", "document"))
check("首条不是 1 级时报错",
      job.status == "failed" and "第一条书签必须是 1 级" in (job.error or ""),
      job.error if job else "")

OOR = TMP / f"{PREFIX}_越界.csv"
with OOR.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["层级", "标题", "页码"])
    writer.writerow([1, "甲", 99])
job = run_convert([PLAIN, OOR], Format("pdf-outline-import", "document"))
check("页码越界时报错",
      job.status == "failed" and "超出范围" in (job.error or ""),
      job.error if job else "")

NOCOL = TMP / f"{PREFIX}_缺列.csv"
with NOCOL.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["层级", "名字"])
    writer.writerow([1, "甲"])
job = run_convert([PLAIN, NOCOL], Format("pdf-outline-import", "document"))
check("缺「页码」列时报错",
      job.status == "failed" and "缺少" in (job.error or ""),
      job.error if job else "")

job = run_convert([PLAIN], Format("pdf-outline-import", "document"))
check("只给 PDF 时报错",
      job.status == "failed" and "2 个文件" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-bookmark-copy ===")
TARGET = TMP / f"{PREFIX}_目标.pdf"
make_pdf(TARGET, 2)
job = run_convert([TARGET, SRC], Format("pdf-bookmark-copy", "document"))
check("pdf-bookmark-copy 完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
copied = Path(job.output) if job and job.output else None
check("产物名带 -书签移植",
      bool(copied) and copied.name.endswith("-书签移植.pdf"),
      copied.name if copied else "")
if copied and copied.is_file():
    doc = pymupdf.open(copied)
    toc = doc.get_toc(simple=True)
    doc.close()
    check("三条书签搬到目标", len(toc) == 3, str(toc))
    check("越界页码夹到末页（2 页）",
          [item[2] for item in toc] == [1, 2, 2], str([item[2] for item in toc]))

job = run_convert([SRC, SRC], Format("pdf-bookmark-copy", "document"))
check("目标已有书签时默认拒绝",
      job.status == "failed" and "outline-overwrite" in (job.error or ""),
      job.error if job else "")

job = run_convert([TARGET, PLAIN], Format("pdf-bookmark-copy", "document"))
check("母版没有书签时报错",
      job.status == "failed" and "没有书签" in (job.error or ""),
      job.error if job else "")

job = run_convert([TARGET], Format("pdf-bookmark-copy", "document"))
check("只给一个文件时报错",
      job.status == "failed" and "正好 2 个" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：{passed} 通过 / {failed} 失败")
if failed:
    raise SystemExit(1)
