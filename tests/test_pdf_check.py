"""PDF 质检与维护验收：图片提取增强 / 书签校准 / 交付前体检。

覆盖：
- pdf-images：最小边长阈值、按页子目录、纯遮罩跳过与参数校验；
- pdf-outline-shift：整体平移、越界钳制、丢弃越界、层级保留与参数校验；
- pdf-check：混排纸张、低清图片、空白页、未嵌入字体、标准 14 字体的清白判定。
"""
from __future__ import annotations

import io
import json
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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_check"

PREFIX = "pdfcheck_test"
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


def png_bytes(width: int, height: int, color=(30, 120, 210)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (width, height), color).save(buf, "PNG")
    return buf.getvalue()


def make_pdf(path: Path, count: int, width: float = 500,
             height: float = 700) -> None:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page(width=width, height=height)
        page.insert_text((60, 90), f"P{index + 1}", fontsize=18)
    doc.save(path)
    doc.close()


print("\n=== 1. pdf-images 增强 ===")
IMGPDF = TMP / f"{PREFIX}_带图.pdf"
doc = pymupdf.open()
page = doc.new_page(width=500, height=700)
page.insert_text((40, 60), "IMG PAGE", fontsize=14)
page.insert_image(pymupdf.Rect(40, 100, 240, 300), stream=png_bytes(300, 300))
page.insert_image(pymupdf.Rect(300, 100, 312, 112), stream=png_bytes(12, 12))
doc.save(IMGPDF)
doc.close()

job = run_convert([IMGPDF], Format("pdf-images", "document"))
check("pdf-images 默认完成", job.status == "done", job.error if job else "")
small_dir = Path(job.output) if job.output else None
names = sorted(p.name for p in small_dir.iterdir()) if small_dir else []
check("默认阈值跳过小图", len(names) == 1 and names[0].startswith("p01-img"),
      str(names))

job = run_convert([IMGPDF], Format("pdf-images", "document"),
                  {"image_min_size": 8})
names = sorted(p.name for p in Path(job.output).iterdir())
check("调低阈值后小图也导出", len(names) == 2, str(names))

job = run_convert([IMGPDF], Format("pdf-images", "document"),
                  {"image_per_page": True, "image_min_size": 8})
root_dir = Path(job.output)
sub_dirs = sorted(p.name for p in root_dir.iterdir() if p.is_dir())
check("按页建子目录 p01", sub_dirs == ["p01"], str(sub_dirs))
check("子目录里两张图都在",
      len(list((root_dir / "p01").glob("*.png"))) == 2,
      str(sorted(p.name for p in (root_dir / "p01").iterdir())))

job = run_convert([IMGPDF], Format("pdf-images", "document"),
                  {"image_min_size": 0})
check("最小边长 0 被拒绝",
      job.status == "failed" and "1-2000" in (job.error or ""),
      job.error if job else "")
job = run_convert([IMGPDF], Format("pdf-images", "document"),
                  {"image_min_size": "big"})
check("最小边长非数字被拒绝",
      job.status == "failed" and "整数" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-outline-shift ===")
TOCPDF = TMP / f"{PREFIX}_书签.pdf"
doc = pymupdf.open()
for index in range(5):
    doc.new_page(width=500, height=700).insert_text((60, 90), f"T{index + 1}",
                                                   fontsize=16)
doc.set_toc([[1, "第一章", 1], [2, "第一节", 3], [1, "第二章", 5]])
doc.save(TOCPDF)
doc.close()

targets = [t.ext for t in svc.targets_for(TOCPDF)]
check("PDF 目标含三个新工具",
      all(e in targets for e in ("pdf-outline-shift", "pdf-check")),
      str(targets))

job = run_convert([TOCPDF], Format("pdf-outline-shift", "document"),
                  {"toc_shift": 2})
check("pdf-outline-shift 完成", job.status == "done", job.error if job else "")
shift_path = Path(job.output) if job.output else None
check("产物名带 -书签校准",
      bool(shift_path) and shift_path.name.endswith("-书签校准.pdf"),
      shift_path.name if shift_path else "")
if shift_path and shift_path.is_file():
    doc = pymupdf.open(shift_path)
    toc = doc.get_toc(simple=True)
    doc.close()
    check("书签整体后移 2 页",
          [row[2] for row in toc] == [3, 5, 5], str(toc))
    check("层级与标题保留",
          [row[0] for row in toc] == [1, 2, 1]
          and [row[1] for row in toc] == ["第一章", "第一节", "第二章"], str(toc))

job = run_convert([TOCPDF], Format("pdf-outline-shift", "document"),
                  {"toc_shift": -2, "toc_shift_drop": True})
check("丢弃越界书签后仍完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    toc = doc.get_toc(simple=True)
    doc.close()
    check("越界书签连同子书签一起丢弃",
          [row[2] for row in toc] == [3] and [row[1] for row in toc] == ["第二章"],
          str(toc))

job = run_convert([TOCPDF], Format("pdf-outline-shift", "document"),
                  {"toc_shift": 100, "toc_shift_drop": True})
check("全部越界时明确报错",
      job.status == "failed" and "超出页面范围" in (job.error or ""),
      job.error if job else "")
job = run_convert([TOCPDF], Format("pdf-outline-shift", "document"),
                  {"toc_shift": 0})
check("偏移 0 被拒绝",
      job.status == "failed" and "无需校准" in (job.error or ""),
      job.error if job else "")
job = run_convert([TOCPDF], Format("pdf-outline-shift", "document"),
                  {"toc_shift": "abc"})
check("偏移非数字被拒绝",
      job.status == "failed" and "整数" in (job.error or ""),
      job.error if job else "")

NOTOC = TMP / f"{PREFIX}_无书签.pdf"
make_pdf(NOTOC, 2)
job = run_convert([NOTOC], Format("pdf-outline-shift", "document"),
                  {"toc_shift": 1})
check("没有书签时明确报错",
      job.status == "failed" and "没有书签" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-check ===")
BAD = TMP / f"{PREFIX}_待检.pdf"
doc = pymupdf.open()
p1 = doc.new_page(width=500, height=700)
p1.insert_text((50, 80), "PAGE ONE", fontsize=14)
p1.insert_image(pymupdf.Rect(50, 120, 120, 180), stream=png_bytes(70, 60))
doc.new_page(width=600, height=800)             # 空白页 + 混排纸张
p3 = doc.new_page(width=500, height=700)
p3.insert_text((50, 80), "中文测试", fontsize=14, fontname="china-s")
doc.set_toc([[1, "开始", 1]])
doc.save(BAD)
doc.close()

job = run_convert([BAD], Format("pdf-check", "document"))
check("pdf-check 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
report_path = Path(job.output) if job and job.output else None
check("产物为 JSON 且名带 -体检报告",
      bool(report_path) and report_path.suffix == ".json"
      and report_path.name.endswith("-体检报告.json"),
      report_path.name if report_path else "")
if report_path and report_path.is_file():
    report = json.loads(report_path.read_text(encoding="utf-8"))
    codes = [item["code"] for item in report["issues"]]
    check("页数与概况正确",
          report["pages"] == 3
          and report["summary"]["bookmarks"] == 1
          and report["summary"]["fonts"] >= 2, str(report["summary"]))
    check("报出混排纸张", "page_size_mixed" in codes, str(codes))
    check("报出低清图片", "image_low_dpi" in codes, str(codes))
    check("报出空白页", "blank_page" in codes, str(codes))
    check("报出未嵌入字体", "font_not_embedded" in codes, str(codes))
    check("结论为不通过", report["ok"] is False, str(report["ok"]))
    low = next(i for i in report["issues"] if i["code"] == "image_low_dpi")
    check("低清图片带页码样例", bool(low["samples"])
          and "第 1 页" in low["samples"][0], str(low["samples"]))

CLEAN = TMP / f"{PREFIX}_干净.pdf"
doc = pymupdf.open()
for index in range(3):
    page = doc.new_page(width=500, height=700)
    page.insert_text((60, 90), f"CLEAN {index + 1}", fontsize=14)  # Helvetica
doc.save(CLEAN)
doc.close()
job = run_convert([CLEAN], Format("pdf-check", "document"))
report = json.loads(Path(job.output).read_text(encoding="utf-8"))
codes = [item["code"] for item in report["issues"]]
check("标准 14 字体不算未嵌入", "font_not_embedded" not in codes, str(codes))
check("干净文件结论为通过", report["ok"] is True, str(report["issues"]))

job = run_convert([CLEAN], Format("pdf-check", "document"),
                  {"check_dpi": 10})
check("DPI 阈值过小被拒绝",
      job.status == "failed" and "30-600" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
