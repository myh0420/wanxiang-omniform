"""PDF 编排类验收：自动书签 / 平铺水印 / 批注导出。

覆盖：
- pdf-outline-generate：按字号分级、页眉页脚剔除、已有书签保护、倍率与层级；
- pdf-watermark-tile：整页多次铺排、角度/字号/间距/透明度校验、原文保留；
- pdf-annots-export：CSV 与 JSON 两种产物的字段、行列与格式校验。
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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_compose"

PREFIX = "pdfcompose_test"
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


def make_heading_pdf(path: Path) -> None:
    """4 页：正文 10pt，标题 20/14pt，另加每页重复的 12pt 页眉。"""
    header = "内部资料 仅供审阅"
    body = "这是正文内容用于确定基准字号 ABCDEFG"
    layout = [
        [("第一章 总则", 20, 90), ("1.1 适用范围", 14, 130)],
        [("表 1 数据来源", 11, 160)],
        [("第二章 职责", 20, 90)],
        [("2.1 分工", 14, 130)],
    ]
    doc = pymupdf.open()
    for items in layout:
        page = doc.new_page(width=500, height=700)
        page.insert_text((50, 40), header, fontsize=12, fontname="china-s")
        for text, size, y in items:
            page.insert_text((50, y), text, fontsize=size, fontname="china-s")
        for line in range(6):
            page.insert_text((50, 200 + line * 18), body, fontsize=10,
                             fontname="china-s")
    doc.save(path)
    doc.close()


print("\n=== 1. pdf-outline-generate ===")
HEAD = TMP / f"{PREFIX}_标题.pdf"
make_heading_pdf(HEAD)

targets = [t.ext for t in svc.targets_for(HEAD)]
check("PDF 目标含三个编排工具",
      all(ext in targets for ext in ("pdf-outline-generate",
                                     "pdf-watermark-tile",
                                     "pdf-annots-export")),
      str(targets))

job = run_convert([HEAD], Format("pdf-outline-generate", "document"))
check("pdf-outline-generate 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
outline_path = Path(job.output) if job and job.output else None
check("产物名带 -自动书签",
      bool(outline_path) and outline_path.name.endswith("-自动书签.pdf"),
      outline_path.name if outline_path else "")
outline_expected = [[1, "第一章 总则", 1], [2, "1.1 适用范围", 1],
                    [1, "第二章 职责", 3], [2, "2.1 分工", 4]]
toc: list = []
if outline_path and outline_path.is_file():
    doc = pymupdf.open(outline_path)
    toc = doc.get_toc()
    pages = doc.page_count
    doc.close()
    check("书签层级与页码正确", toc == outline_expected, str(toc))
    check("重复页眉未被写成书签",
          all("内部资料" not in str(item[1]) for item in toc), str(toc))
    check("页数未改变", pages == 4, str(pages))

job = run_convert([outline_path], Format("pdf-outline-generate", "document"))
check("已有书签时默认拒绝覆盖",
      job.status == "failed" and "已有书签" in (job.error or ""),
      job.error if job else "")

job = run_convert([outline_path], Format("pdf-outline-generate", "document"),
                  {"outline_overwrite": True})
check("加 overwrite 后可以重写",
      job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    again = doc.get_toc()
    doc.close()
    check("覆盖后书签仍为 4 条", again == outline_expected, str(again))

job = run_convert([HEAD], Format("pdf-outline-generate", "document"),
                  {"outline_ratio": 2.5})
check("倍率过高时明确报没有标题",
      job.status == "failed" and "没有识别出标题" in (job.error or ""),
      job.error if job else "")

job = run_convert([HEAD], Format("pdf-outline-generate", "document"),
                  {"outline_ratio": 1.05})
check("倍率降到 1.05 时把 11pt 小标题也纳入",
      job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    loose = doc.get_toc()
    doc.close()
    check("倍率 1.05 产生更多书签", len(loose) > len(outline_expected),
          str(len(loose)))
    check("小标题已入书签",
          any("表 1 数据来源" in str(item[1]) for item in loose), str(loose))
check("默认倍率不收录 11pt 小标题",
      all("表 1" not in str(item[1]) for item in toc), str(toc))

job = run_convert([HEAD], Format("pdf-outline-generate", "document"),
                  {"outline_max_level": 1})
check("层级限制为 1 时可完成", job.status == "done",
      job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    flat = doc.get_toc()
    doc.close()
    check("所有书签都是 1 级", all(item[0] == 1 for item in flat), str(flat))

job = run_convert([HEAD], Format("pdf-outline-generate", "document"),
                  {"outline_ratio": 9})
check("倍率超范围时报错",
      job.status == "failed" and "标题倍率需在" in (job.error or ""),
      job.error if job else "")

job = run_convert([HEAD], Format("pdf-outline-generate", "document"),
                  {"outline_max_level": 9})
check("层级超范围时报错",
      job.status == "failed" and "书签层级需在" in (job.error or ""),
      job.error if job else "")

NO_TEXT = TMP / f"{PREFIX}_无文字.pdf"
doc = pymupdf.open()
page = doc.new_page(width=400, height=560)
page.draw_rect(pymupdf.Rect(60, 60, 300, 300), color=(0, 0, 0), width=2)
doc.save(NO_TEXT)
doc.close()
job = run_convert([NO_TEXT], Format("pdf-outline-generate", "document"))
check("无文字层时明确报错",
      job.status == "failed" and "没有文字层" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-watermark-tile ===")
job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": "内部资料", "tile_angle": 30,
                   "tile_size": 20, "tile_gap": 60, "tile_opacity": 15})
check("pdf-watermark-tile 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
tile_path = Path(job.output) if job and job.output else None
check("产物名带 -平铺水印",
      bool(tile_path) and tile_path.name.endswith("-平铺水印.pdf"),
      tile_path.name if tile_path else "")
if tile_path and tile_path.is_file():
    doc = pymupdf.open(tile_path)
    counts = [page.get_text().count("内部资料") for page in doc]
    total_pages = doc.page_count
    original = doc[0].get_text()
    doc.close()
    check("每页多次铺排（≥ 6 次）", all(count >= 6 for count in counts),
          str(counts))
    check("页数未改变", total_pages == 4, str(total_pages))
    check("正文内容保留", "这是正文内容" in original, original[:80])

job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": "COPY", "tile_angle": 0, "tile_size": 16,
                   "tile_gap": 40})
check("角度 0 也能完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    flat_count = doc[0].get_text().count("COPY")
    doc.close()
    check("角度 0 时铺排更密", flat_count > 10, str(flat_count))

job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": ""})
check("水印文字为空时报错",
      job.status == "failed" and "请填写平铺水印文字" in (job.error or ""),
      job.error if job else "")

job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": "内部", "tile_angle": 120})
check("角度超范围时报错",
      job.status == "failed" and "倾斜角度需在" in (job.error or ""),
      job.error if job else "")

job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": "内部", "tile_size": 5})
check("字号超范围时报错",
      job.status == "failed" and "字号需在" in (job.error or ""),
      job.error if job else "")

job = run_convert([HEAD], Format("pdf-watermark-tile", "document"),
                  {"tile_text": "内部", "tile_opacity": 90})
check("不透明度超范围时报错",
      job.status == "failed" and "不透明度需在" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-annots-export ===")
ANNOT = TMP / f"{PREFIX}_批注.pdf"
doc = pymupdf.open()
page = doc.new_page(width=500, height=700)
page.insert_text((50, 80), "审校稿", fontsize=14, fontname="china-s")
note = page.add_text_annot((120, 100), "这里要改成正式抬头")
note.set_info(title="审阅人")
mark = page.add_highlight_annot(pymupdf.Rect(50, 70, 160, 90))
mark.set_info(title="审阅人")
second = doc.new_page(width=500, height=700)
second.insert_text((50, 80), "第二页", fontsize=14, fontname="china-s")
note2 = second.add_text_annot((80, 110), "第二页意见")
note2.set_info(title="李四")
doc.save(ANNOT)
doc.close()

job = run_convert([ANNOT], Format("pdf-annots-export", "document"))
check("列批注 CSV 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
csv_path = Path(job.output) if job and job.output else None
check("默认产物是 CSV 且带 -批注",
      bool(csv_path) and csv_path.suffix == ".csv"
      and csv_path.stem.endswith("-批注"),
      csv_path.name if csv_path else "")
if csv_path and csv_path.is_file():
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    check("表头字段完整",
          rows[0] == ["页", "类型", "作者", "内容", "修改时间",
                      "左", "上", "右", "下"], str(rows[0]))
    check("三条批注全部导出", len(rows) == 4, str(len(rows)))
    contents = " ".join(row[3] for row in rows[1:])
    check("批注正文写入", "这里要改成正式抬头" in contents, contents)
    check("第二页批注写入", "第二页意见" in contents, contents)
    check("批注作者写入", "李四" in " ".join(row[2] for row in rows[1:]),
          str(rows))
    check("批注页码为 1 基",
          rows[1][0] == "1" and rows[3][0] == "2",
          f"{rows[1][0]} / {rows[3][0]}")
    check("高亮类型被识别",
          any(row[1] == "Highlight" for row in rows[1:]),
          str([row[1] for row in rows[1:]]))

job = run_convert([ANNOT], Format("pdf-annots-export", "document"),
                  {"annots_format": "json"})
check("JSON 格式完成", job.status == "done", job.error if job else "")
json_path = Path(job.output) if job and job.output else None
check("JSON 产物扩展名正确",
      bool(json_path) and json_path.suffix == ".json",
      json_path.name if json_path else "")
if json_path and json_path.is_file():
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 计数正确", payload.get("count") == 3, str(payload.get("count")))
    first_item = (payload.get("annotations") or [{}])[0]
    check("JSON 字段齐全",
          {"page", "type", "author", "content", "modified", "rect"}
          <= set(first_item), str(sorted(first_item)))
    check("JSON 矩形是四个数字", len(first_item.get("rect") or []) == 4,
          str(first_item.get("rect")))

PLAIN = TMP / f"{PREFIX}_无批注.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=560).insert_text((40, 60), "PLAIN",
                                               fontsize=14)
doc.save(PLAIN)
doc.close()
job = run_convert([PLAIN], Format("pdf-annots-export", "document"))
check("没有批注时明确报错",
      job.status == "failed" and "没有批注" in (job.error or ""),
      job.error if job else "")

job = run_convert([ANNOT], Format("pdf-annots-export", "document"),
                  {"annots_format": "xml"})
check("格式非法时报错",
      job.status == "failed" and "只支持 csv / json" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
