"""批次 62：装订标记 / 加订口 / 书脊条 的引擎级测试。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_binding"

PREFIX = "pdfbind_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
for leftover in list(OUT.glob(f"{PREFIX}*")) + list(TMP.glob(f"{PREFIX}*")):
    if leftover.is_dir():
        shutil.rmtree(leftover, ignore_errors=True)
    else:
        leftover.unlink(missing_ok=True)

MM = 25.4 / 72.0

passed = 0
failed = 0


def line_items(page) -> list:
    """取出页面里所有线段（text/drawing 里的 rect 填充不算）。"""
    out = []
    for drawing in page.get_drawings():
        for item in drawing["items"]:
            if item[0] == "l":
                out.append((item[1], item[2]))
    return out


def circle_items(page) -> list:
    return [d for d in page.get_drawings()
            if len(d["items"]) == 4 and d["items"][0][0] == "c"]


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


def make_book(path: Path, pages: int = 2) -> Path:
    """A5 正文页（420x595pt），左上有文字，方便观察内容有没有被挪动。"""
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=420, height=595)
        page.insert_text((60, 80), f"CHAPTER {index + 1}", fontsize=18)
        page.draw_rect(pymupdf.Rect(60, 100, 360, 140), color=(0.2, 0.3, 0.6),
                       width=1)
    doc.save(str(path))
    doc.close()
    return path


svc = build_service()


class Out:
    def __init__(self, job):
        self.ok = bool(job) and job.status == "done"
        self.error = (job.error if job else "") or ""
        self.output = job.output if job else None


def run(src: Path, target: str, preset: dict | None = None):
    job_id = svc.convert([src], Format(target, "document"),
                         preset=preset or {})
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


BOOK = make_book(TMP / f"{PREFIX}_书稿.pdf", 2)
COVER = make_book(TMP / f"{PREFIX}_封面.pdf", 1)

print("=== 1. pdf-binding-marks 装订标记 ===")
result, out = run(BOOK, "pdf-binding-marks")
check("默认参数完成", result.ok, result.error)
check("产物名带 -装订标记",
      out is not None and out.name == f"{PREFIX}_书稿-装订标记.pdf",
      out.name if out else "")
marks = pymupdf.open(str(out)) if out else pymupdf.open()
check("页数不变", marks.page_count == 2, str(marks.page_count))
check("默认只画订口线（每页 1 条）",
      len(line_items(marks[0])) == 1, str(len(line_items(marks[0]))))
check("页数原样保留", abs(marks[0].rect.width - 420) < 0.5,
      str(marks[0].rect))
line_x = line_items(marks[0])[0][0].x
check("订口线距左边 10mm",
      abs(line_x - 10 / MM) < 1.2, f"{line_x:.2f} vs {10 / MM:.2f}")
marks.close()

result, out = run(BOOK, "pdf-binding-marks",
                  {"bind_holes": "3", "bind_hole_gap": "60"})
check("三个钻孔完成", result.ok, result.error)
holes = pymupdf.open(str(out)) if out else pymupdf.open()
check("每页线段 ≥ 7（1 条订口线 + 3 孔 × 2 笔）",
      len(line_items(holes[0])) >= 7, str(len(line_items(holes[0]))))
circles = circle_items(holes[0])
check("三个孔画成了圆", len(circles) == 3, str(len(circles)))
holes.close()

result, out = run(BOOK, "pdf-binding-marks",
                  {"bind_side": "top", "bind_holes": "2",
                   "bind_hole_gap": "80"})
check("上边装订完成", result.ok, result.error)
top_doc = pymupdf.open(str(out)) if out else pymupdf.open()
top_seg = line_items(top_doc[0])[0]
check("上边装订线是水平的",
      abs(top_seg[0].y - top_seg[1].y) < 0.5,
      f"{top_seg[0]} -> {top_seg[1]}")
top_doc.close()

result, _ = run(BOOK, "pdf-binding-marks", {"bind_side": "bottom"})
check("非法装订边被拒绝",
      not result.ok and "left / right / top" in result.error, result.error)

result, _ = run(BOOK, "pdf-binding-marks", {"bind_margin": "60"})
check("订口距离越界被拒绝",
      not result.ok and "2-50" in result.error, result.error)

result, _ = run(BOOK, "pdf-binding-marks", {"bind_holes": "12"})
check("钻孔数量越界被拒绝",
      not result.ok and "0-10" in result.error, result.error)

result, _ = run(BOOK, "pdf-binding-marks", {"bind_hole_size": "20"})
check("孔径越界被拒绝",
      not result.ok and "2-12" in result.error, result.error)

result, _ = run(BOOK, "pdf-binding-marks", {"bind_hole_gap": "5"})
check("孔距越界被拒绝",
      not result.ok and "10-200" in result.error, result.error)

result, _ = run(BOOK, "pdf-binding-marks", {"bind_line": "off",
                                            "bind_holes": "0"})
check("关掉订口线且不钻孔时仍成功", result.ok, result.error)
if result.ok:
    blank = pymupdf.open(str(result.output))
    check("此时页面没有任何新增线段",
          len(line_items(blank[0])) == 0, str(len(line_items(blank[0]))))
    blank.close()

print("=== 2. pdf-gutter-add 加订口 ===")
result, out = run(BOOK, "pdf-gutter-add")
check("默认加订口完成", result.ok, result.error)
check("产物名带 -加订口",
      out is not None and out.name == f"{PREFIX}_书稿-加订口.pdf",
      out.name if out else "")
gutter = pymupdf.open(str(out)) if out else pymupdf.open()
grown = gutter[0].rect.width
check("左侧加 3mm：纸面变宽 420 + 8.5pt",
      abs(grown - (420 + 3 / MM)) < 1.0, f"{grown:.2f}")
kind, trim = gutter.xref_get_key(gutter[0].xref, "TrimBox")
check("原纸面写进 TrimBox", kind == "array" and "420" in trim, str(trim))
text_after = gutter[0].search_for("CHAPTER")[0].x0
text_before = 60.0
check("内容整体右移约 3mm（不被裁掉）",
      text_after - text_before >= 7.0, f"{text_after:.2f}")
gutter.close()

result, out = run(BOOK, "pdf-gutter-add", {"gutter_side": "right",
                                            "gutter_size": "8"})
check("右侧加 8mm 完成", result.ok, result.error)
right_doc = pymupdf.open(str(out)) if out else pymupdf.open()
check("纸面宽 420 + 22.7pt",
      abs(right_doc[0].rect.width - (420 + 8 / MM)) < 1.0,
      f"{right_doc[0].rect.width:.2f}")
check("右侧加订口不移动内容",
      abs(right_doc[0].search_for("CHAPTER")[0].x0 - 60.0) < 1.0,
      str(right_doc[0].search_for("CHAPTER")[0].x0))
right_doc.close()

result, out = run(BOOK, "pdf-gutter-add", {"gutter_side": "top",
                                           "gutter_size": "5"})
check("上边加 5mm 完成", result.ok, result.error)
top_doc = pymupdf.open(str(out)) if out else pymupdf.open()
check("纸面高 595 + 14.2pt",
      abs(top_doc[0].rect.height - (595 + 5 / MM)) < 1.0,
      f"{top_doc[0].rect.height:.2f}")
check("内容整体下移约 5mm",
      top_doc[0].search_for("CHAPTER")[0].y0 - 60.0 >= 12.0,
      str(top_doc[0].search_for("CHAPTER")[0].y0))
top_doc.close()

result, _ = run(BOOK, "pdf-gutter-add", {"gutter_side": "middle"})
check("非法订口方向被拒绝",
      not result.ok and "left / right / top / bottom" in result.error,
      result.error)

result, _ = run(BOOK, "pdf-gutter-add", {"gutter_size": "60"})
check("订口宽度越界被拒绝",
      not result.ok and "0.1-50" in result.error, result.error)

print("=== 3. pdf-spine 书脊条 ===")
result, out = run(BOOK, "pdf-spine", {"spine_pages": "200",
                                       "spine_text": "万象测试"})
check("书脊条生成完成", result.ok, result.error)
check("产物名带 -书脊",
      out is not None and out.name == f"{PREFIX}_书稿-书脊.pdf",
      out.name if out else "")
spine = pymupdf.open(str(out)) if out else pymupdf.open()
check("只有一页", spine.page_count == 1, str(spine.page_count))
# 200 页 80g：100 张 × 0.1mm = 10mm，出血 3mm → 宽 16mm
expect_w = (10 + 6) / MM
check("书脊宽 = 推算厚度 + 两侧出血",
      abs(spine[0].rect.width - expect_w) < 1.5,
      f"{spine[0].rect.width:.2f} vs {expect_w:.2f}")
expect_h = 595 + 6 / MM
check("书脊高 = 正文高 + 两侧出血",
      abs(spine[0].rect.height - expect_h) < 1.5,
      f"{spine[0].rect.height:.2f} vs {expect_h:.2f}")
# 中文竖排是逐字落位，抽取结果会一字一行，按首尾字检查
spine_text = spine[0].get_text()
check("书脊文字可提取（首字与末字都在）",
      "万" in spine_text and "试" in spine_text,
      repr(spine_text[:40]))
check("书脊文字逐字居中（四字四行）",
      len([ln for ln in spine_text.splitlines() if ln.strip()]) == 4,
      repr(spine_text))
spine.close()

result, out = run(BOOK, "pdf-spine", {"spine_thickness": "8"})
check("直接指定厚度完成", result.ok, result.error)
explicit = pymupdf.open(str(out)) if out else pymupdf.open()
check("厚度 8mm → 宽 14mm",
      abs(explicit[0].rect.width - 14 / MM) < 1.2,
      f"{explicit[0].rect.width:.2f}")
explicit.close()

result, out = run(BOOK, "pdf-spine", {"spine_pages": "120",
                                       "spine_marks": "off"})
check("关掉裁切标记完成", result.ok, result.error)
if result.ok:
    plain = pymupdf.open(str(result.output))
    check("无标记时没有线段", len(line_items(plain[0])) == 0,
          str(len(line_items(plain[0]))))
    plain.close()

result, out = run(BOOK, "pdf-spine", {"spine_pages": "120",
                                       "spine_marks": "on"})
on_doc = pymupdf.open(str(out)) if out else pymupdf.open()
check("开标记时有四角十字与两条边界线（≥ 10 段）",
      len(line_items(on_doc[0])) >= 10,
      str(len(line_items(on_doc[0]))))
on_doc.close()

result, _ = run(BOOK, "pdf-spine", {"spine_pages": "1"})
check("总页数过小被拒绝",
      not result.ok and "2-4000" in result.error, result.error)

result, _ = run(BOOK, "pdf-spine", {"spine_pages": "200",
                                     "spine_paper": "400"})
check("纸张克重越界被拒绝",
      not result.ok and "50-250" in result.error, result.error)

result, _ = run(BOOK, "pdf-spine", {"spine_thickness": "80"})
check("书脊厚度越界被拒绝",
      not result.ok and "1-60" in result.error, result.error)

result, _ = run(BOOK, "pdf-spine", {"spine_pages": "200",
                                     "spine_bleed": "20"})
check("书脊出血越界被拒绝",
      not result.ok and "0-10" in result.error, result.error)

result, _ = run(BOOK, "pdf-spine", {"spine_pages": "200",
                                     "spine_text": "字" * 90})
check("书脊文字过长被拒绝",
      not result.ok and "80" in result.error, result.error)

result, _ = run(BOOK, "pdf-spine", {"spine_pages": "4000",
                                     "spine_paper": "250"})
check("超厚书脊提示直接指定厚度",
      not result.ok and "书脊厚度" in result.error, result.error)

result, out = run(COVER, "pdf-spine", {"spine_pages": "320",
                                        "spine_text": "长篇小说"})
check("单页封面也能出书脊", result.ok, result.error)
if out:
    cover = pymupdf.open(str(out))
    # 320 页 80g = 160 × 0.1 = 16mm
    check("320 页 80g 推算 16mm+6mm 出血",
          abs(cover[0].rect.width - 22 / MM) < 1.6,
          f"{cover[0].rect.width:.2f}")
    cover.close()

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(0 if failed == 0 else 1)
