"""PDF 双输入能力验收：两版对比 / CSV 回填表单。

覆盖：
- pdf-compare：逐页状态（same/changed/added/removed）、像素差异、仅位置变化、
  阈值调节、源文件数量与类型校验；
- pdf-forms-import：按字段名回填、导出 CSV 往返、缺失字段容忍与全缺失报错、
  压平模式、GBK 编码 CSV、缺列报错。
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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_pair"

PREFIX = "pdfpair_test"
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


def make_page(doc, text: str, at=(50, 80), size=14):
    page = doc.new_page(width=500, height=700)
    page.insert_text(at, text, fontsize=size, fontname="china-s")
    return page


print("\n=== 1. pdf-compare ===")
OLD = TMP / f"{PREFIX}_原版.pdf"
NEW = TMP / f"{PREFIX}_新版.pdf"

doc = pymupdf.open()
make_page(doc, "第一章 总则")
make_page(doc, "付款方式：电汇")
make_page(doc, "附件说明", size=40)
doc.save(OLD)
doc.close()

doc = pymupdf.open()
make_page(doc, "第一章 总则")
make_page(doc, "付款方式：月结")
make_page(doc, "附件说明", at=(220, 200), size=40)   # 文字相同、位置变化
make_page(doc, "新增条款")
doc.save(NEW)
doc.close()

targets = [t.ext for t in svc.targets_for(OLD)]
check("PDF 目标含两个双输入工具",
      "pdf-compare" in targets and "pdf-forms-import" in targets,
      str(targets[-6:]))

job = run_convert([OLD, NEW], Format("pdf-compare", "document"))
check("pdf-compare 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
report_path = Path(job.output) if job and job.output else None
check("产物名带 -对比报告",
      bool(report_path) and report_path.name.endswith("-对比报告.json"),
      report_path.name if report_path else "")

if report_path and report_path.is_file():
    data = json.loads(report_path.read_text(encoding="utf-8"))
    check("记录两版页数", (data.get("pages_old"), data.get("pages_new")) == (3, 4),
          f"{data.get('pages_old')}/{data.get('pages_new')}")
    pages = data.get("pages") or []
    check("逐页条目数取较大页数", len(pages) == 4, str(len(pages)))
    status_by_page = {item["page"]: item["status"] for item in pages}
    check("第 1 页无改动", status_by_page.get(1) == "same", str(status_by_page))
    check("第 2 页文字改动", status_by_page.get(2) == "changed", str(status_by_page))
    check("第 3 页仅位移也算改动", status_by_page.get(3) == "changed",
          str(status_by_page))
    check("第 4 页标为新增", status_by_page.get(4) == "added", str(status_by_page))
    page3 = next(item for item in pages if item["page"] == 3)
    check("第 3 页文本未变", page3.get("text_changed") is False, str(page3))
    check("第 3 页像素差异大于 0", page3.get("pixel_diff_percent", 0) > 0,
          str(page3))
    page2 = next(item for item in pages if item["page"] == 2)
    check("第 2 页记录两侧字数", page2.get("chars_a", 0) > 0
          and page2.get("chars_b", 0) > 0, str(page2))
    summary = data.get("summary") or {}
    check("汇总统计改动/新增页",
          summary.get("added") == 1 and 2 in (summary.get("changed_pages") or []),
          str(summary))
    check("汇总标记为存在差异", summary.get("identical") is False, str(summary))
    check("阈值写进报告", data.get("threshold_percent") == 0.5,
          str(data.get("threshold_percent")))

job = run_convert([OLD, NEW], Format("pdf-compare", "document"),
                  {"compare_threshold": "20"})
data = json.loads(Path(job.output).read_text(encoding="utf-8")) \
    if job.status == "done" else {}
check("放宽阈值后纯位移页判为一致",
      job.status == "done"
      and next(i for i in data["pages"] if i["page"] == 3)["status"] == "same",
      job.error or "")

job = run_convert([OLD], Format("pdf-compare", "document"))
check("只给一个文件时明确报错",
      job.status == "failed" and "正好 2 个" in (job.error or ""),
      job.error if job else "")

job = run_convert([OLD, NEW, OLD], Format("pdf-compare", "document"))
check("给三个文件时同样报错",
      job.status == "failed" and "正好 2 个" in (job.error or ""),
      job.error if job else "")

job = run_convert([OLD, TMP / f"{PREFIX}_说明.csv"],
                  Format("pdf-compare", "document"))
check("第二个文件不是 PDF 时报错",
      job.status == "failed" and "只接受两个 PDF" in (job.error or ""),
      job.error if job else "")

job = run_convert([OLD, NEW], Format("pdf-compare", "document"),
                  {"compare_threshold": "abc"})
check("阈值非数字时报错",
      job.status == "failed" and "阈值" in (job.error or ""),
      job.error if job else "")

job = run_convert([OLD, NEW], Format("pdf-compare", "document"),
                  {"compare_threshold": "50"})
check("阈值超出范围时报错",
      job.status == "failed" and "0.01-20" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-forms-import ===")
FORM = TMP / f"{PREFIX}_表单.pdf"
doc = pymupdf.open()
page = doc.new_page(width=500, height=700)
page.insert_text((50, 60), "报销单", fontsize=14, fontname="china-s")
for name, rect in (("姓名", (50, 100, 250, 122)),
                   ("部门", (50, 140, 250, 162)),
                   ("金额", (50, 180, 250, 202))):
    widget = pymupdf.Widget()
    widget.field_name = name
    widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
    widget.rect = pymupdf.Rect(*rect)
    widget.field_value = ""
    page.add_widget(widget)
doc.save(FORM)
doc.close()

job = run_convert([FORM], Format("pdf-forms-export", "document"))
check("先用 pdf-forms-export 导出对照表",
      job.status == "done" and Path(job.output).suffix == ".csv",
      job.error if job else "")
exported = Path(job.output) if job.status == "done" else None
if exported and exported.is_file():
    with exported.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    check("导出表头含字段名与当前值",
          rows and "字段名" in rows[0] and "当前值" in rows[0], str(rows[:1]))
    check("导出三个字段", len(rows) - 1 == 3, str(len(rows) - 1))

VALUES = TMP / f"{PREFIX}_表单值.csv"
with VALUES.open("w", encoding="utf-8-sig", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["页码", "字段名", "类型", "当前值", "备选值", "只读"])
    writer.writerow(["1", "姓名", "Text", "张三", "", "否"])
    writer.writerow(["1", "部门", "Text", "财务部", "", "否"])
    writer.writerow(["1", "金额", "Text", "1280.00", "", "否"])

job = run_convert([FORM, VALUES], Format("pdf-forms-import", "document"))
check("pdf-forms-import 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
filled_path = Path(job.output) if job and job.output else None
check("产物名带 -表单回填",
      bool(filled_path) and filled_path.name.endswith("-表单回填.pdf"),
      filled_path.name if filled_path else "")

if filled_path and filled_path.is_file():
    doc = pymupdf.open(filled_path)
    values = {}
    for page in doc:
        for widget in page.widgets() or []:
            values[widget.field_name] = widget.field_value
    doc.close()
    check("三个字段都回填成功",
          values.get("姓名") == "张三" and values.get("部门") == "财务部"
          and values.get("金额") == "1280.00", str(values))

PARTIAL = TMP / f"{PREFIX}_部分字段.csv"
with PARTIAL.open("w", encoding="utf-8", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["字段名", "当前值"])
    writer.writerow(["姓名", "李四"])
    writer.writerow(["备注", "不存在的字段"])
job = run_convert([FORM, PARTIAL], Format("pdf-forms-import", "document"))
check("部分字段缺失仍完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    values = {w.field_name: w.field_value
              for page in doc for w in (page.widgets() or [])}
    doc.close()
    check("命中字段写入、缺失字段忽略", values.get("姓名") == "李四"
          and values.get("部门") == "", str(values))

MISS = TMP / f"{PREFIX}_全不匹配.csv"
with MISS.open("w", encoding="utf-8", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["字段名", "当前值"])
    writer.writerow(["编号", "A-1"])
job = run_convert([FORM, MISS], Format("pdf-forms-import", "document"))
check("字段全不匹配时明确报错",
      job.status == "failed" and "都不存在" in (job.error or ""),
      job.error if job else "")

GBK = TMP / f"{PREFIX}_GBK.csv"
GBK.write_text("字段名,当前值\n部门,人事部\n", encoding="gbk")
job = run_convert([FORM, GBK], Format("pdf-forms-import", "document"))
check("GBK 编码 CSV 也能读", job.status == "done", job.error if job else "")

FLAT = TMP / f"{PREFIX}_压平.csv"
with FLAT.open("w", encoding="utf-8", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["字段名", "当前值"])
    writer.writerow(["姓名", "王五"])
job = run_convert([FORM, FLAT], Format("pdf-forms-import", "document"),
                  {"flatten": True})
check("压平模式完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(job.output)
    check("压平后不再是表单 PDF", not doc.is_form_pdf, str(doc.is_form_pdf))
    text = "".join(page.get_text() for page in doc)
    doc.close()
    check("压平后文字并入页面", "王五" in text, text[:80])

NOCOL = TMP / f"{PREFIX}_缺列.csv"
with NOCOL.open("w", encoding="utf-8", newline="") as handle:
    writer = csv.writer(handle)
    writer.writerow(["名字", "值"])
    writer.writerow(["姓名", "赵六"])
job = run_convert([FORM, NOCOL], Format("pdf-forms-import", "document"))
check("CSV 缺「字段名」列时报错",
      job.status == "failed" and "字段名" in (job.error or ""),
      job.error if job else "")

job = run_convert([FORM], Format("pdf-forms-import", "document"))
check("只有一个文件时报错",
      job.status == "failed" and "2 个文件" in (job.error or ""),
      job.error if job else "")

PLAIN = TMP / f"{PREFIX}_无表单.pdf"
doc = pymupdf.open()
make_page(doc, "普通正文")
doc.save(PLAIN)
doc.close()
job = run_convert([PLAIN, VALUES], Format("pdf-forms-import", "document"))
check("目标文件没有表单时报错",
      job.status == "failed" and "AcroForm" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：{passed} 通过 / {failed} 失败")
if failed:
    raise SystemExit(1)
