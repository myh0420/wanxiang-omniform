"""PDF 审校报告验收：批注统计 / 书签编号 / 关键词检索。

覆盖：
- pdf-annot-summary：类型/作者/页面三种维度汇总、未署名归类、无批注报错；
- pdf-outline-number：按层级生成 1 / 1.1 编号、默认跳过已有编号、强制模式重排、幂等；
- pdf-text-find：多关键词命中页与上下文、页数去重、CSV/JSON 两种产物、未命中与上限。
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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_report"

PREFIX = "pdfreport_test"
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


print("\n=== 1. pdf-annot-summary ===")
ANNOT = TMP / f"{PREFIX}_批注.pdf"
doc = pymupdf.open()
page1 = doc.new_page(width=500, height=700)
page1.insert_text((50, 80), "审校稿", fontsize=14, fontname="china-s")
note = page1.add_text_annot((120, 100), "改成正式抬头")
note.set_info(title="审阅人")
mark = page1.add_highlight_annot(pymupdf.Rect(50, 70, 160, 90))
mark.set_info(title="审阅人")
note2 = page1.add_text_annot((200, 300), "这里补一句")
note2.set_info(title="")
page2 = doc.new_page(width=500, height=700)
page2.insert_text((50, 80), "第二页", fontsize=14, fontname="china-s")
note3 = page2.add_text_annot((80, 110), "第二页意见")
note3.set_info(title="李四")
mark2 = page2.add_underline_annot(pymupdf.Rect(50, 100, 140, 120))
mark2.set_info(title="李四")
doc.save(ANNOT)
doc.close()

targets = [t.ext for t in svc.targets_for(ANNOT)]
check("PDF 目标含三个报告工具",
      all(ext in targets for ext in ("pdf-annot-summary",
                                     "pdf-outline-number",
                                     "pdf-text-find")),
      str(targets))

job = run_convert([ANNOT], Format("pdf-annot-summary", "document"))
check("pdf-annot-summary 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
summary_path = Path(job.output) if job and job.output else None
check("产物名带 -批注统计",
      bool(summary_path) and summary_path.name.endswith("-批注统计.json"),
      summary_path.name if summary_path else "")
if summary_path and summary_path.is_file():
    data = json.loads(summary_path.read_text(encoding="utf-8"))
    check("批注总数为 5", data.get("total") == 5, str(data.get("total")))
    types = {item["type"]: item["count"] for item in data.get("by_type", [])}
    check("按类型统计正确",
          types.get("Text") == 3 and types.get("Highlight") == 1
          and types.get("Underline") == 1, str(types))
    authors = {item["author"]: item["count"]
               for item in data.get("by_author", [])}
    check("按作者统计正确",
          authors.get("审阅人") == 2 and authors.get("李四") == 2, str(authors))
    check("未署名批注单独归类",
          authors.get("（未署名）") == 1, str(authors))
    pages = {item["page"]: item["count"] for item in data.get("by_page", [])}
    check("按页面统计正确", pages == {1: 3, 2: 2}, str(pages))
    check("统计页数为 2", data.get("page_count_with_annots") == 2,
          str(data.get("page_count_with_annots")))
    first_author = (data.get("by_author") or [{}])[0]
    check("作者分项带类型明细",
          first_author.get("types", {}).get("Text") in (1, 2),
          str(first_author))

PLAIN = TMP / f"{PREFIX}_无批注.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=560).insert_text((40, 60), "PLAIN",
                                               fontsize=14)
doc.save(PLAIN)
doc.close()
job = run_convert([PLAIN], Format("pdf-annot-summary", "document"))
check("没有批注时明确报错",
      job.status == "failed" and "没有批注" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-outline-number ===")
OUTLINE = TMP / f"{PREFIX}_书签.pdf"
doc = pymupdf.open()
for index in range(4):
    doc.new_page(width=500, height=700).insert_text(
        (50, 80), f"P{index + 1}", fontsize=16)
doc.set_toc([[1, "总则", 1], [2, "适用范围", 1], [2, "名词解释", 2],
             [1, "职责", 3], [2, "分工", 3], [2, "考核", 4]])
doc.save(OUTLINE)
doc.close()

job = run_convert([OUTLINE], Format("pdf-outline-number", "document"))
check("pdf-outline-number 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
number_path = Path(job.output) if job and job.output else None
check("产物名带 -书签编号",
      bool(number_path) and number_path.name.endswith("-书签编号.pdf"),
      number_path.name if number_path else "")
if number_path and number_path.is_file():
    doc = pymupdf.open(number_path)
    toc = doc.get_toc()
    doc.close()
    titles = [item[1] for item in toc]
    check("层级不变",
          [item[0] for item in toc] == [1, 2, 2, 1, 2, 2], str(toc))
    check("编号按层级递增",
          titles == ["1 总则", "1.1 适用范围", "1.2 名词解释",
                     "2 职责", "2.1 分工", "2.2 考核"], str(titles))

    job2 = run_convert([number_path], Format("pdf-outline-number", "document"))
    check("已编号文件默认跳过不重复加号",
          job2.status == "failed" and "都已带编号" in (job2.error or ""),
          job2.error if job2 else "")

job = run_convert([OUTLINE], Format("pdf-outline-number", "document"),
                  {"outline_number_sep": "-", "outline_number_suffix": "、"})
check("自定义分隔符与后缀可完成", job.status == "done",
      job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    titles = [item[1] for item in doc.get_toc()]
    doc.close()
    check("分隔符与后缀生效",
          titles[0] == "1、总则" and titles[1] == "1-1、适用范围", str(titles))

job = run_convert([number_path], Format("pdf-outline-number", "document"),
                  {"outline_number_force": True, "outline_number_sep": "."})
check("强制模式可重排已有编号",
      job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    titles = [item[1] for item in doc.get_toc()]
    doc.close()
    check("强制重排后编号不叠加",
          titles == ["1 总则", "1.1 适用范围", "1.2 名词解释",
                     "2 职责", "2.1 分工", "2.2 考核"], str(titles))

job = run_convert([OUTLINE], Format("pdf-outline-number", "document"),
                  {"outline_number_sep": "  "})
check("分隔符为纯空白时报错",
      job.status == "failed" and "分隔符" in (job.error or ""),
      job.error if job else "")

job = run_convert([OUTLINE], Format("pdf-outline-number", "document"),
                  {"outline_number_suffix": ">>>>"})
check("后缀过长时报错",
      job.status == "failed" and "编号后缀" in (job.error or ""),
      job.error if job else "")

job = run_convert([PLAIN], Format("pdf-outline-number", "document"))
check("没有书签时提示先生成",
      job.status == "failed" and "没有书签" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-text-find ===")
FIND = TMP / f"{PREFIX}_检索.pdf"
doc = pymupdf.open()
body1 = "第一段讲合同履约，甲方应当按月付款，乙方按期交付。"
page1 = doc.new_page(width=500, height=700)
page1.insert_text((50, 80), body1, fontsize=12, fontname="china-s")
page1.insert_text((50, 120), "补充：甲方逾期付款需支付违约金。", fontsize=12,
                  fontname="china-s")
page2 = doc.new_page(width=500, height=700)
page2.insert_text((50, 80), "第二段只讲验收标准，不提付款。", fontsize=12,
                  fontname="china-s")
doc.save(FIND)
doc.close()

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "甲方"})
check("pdf-text-find 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
find_path = Path(job.output) if job and job.output else None
check("默认产物是 CSV 且带 -检索",
      bool(find_path) and find_path.suffix == ".csv"
      and find_path.stem.endswith("-检索"),
      find_path.name if find_path else "")
if find_path and find_path.is_file():
    with find_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    check("表头为 页/关键词/上下文", rows[0] == ["页", "关键词", "上下文"],
          str(rows[0]))
    check("命中两处（同页两次）", len(rows) == 3, str(len(rows)))
    check("命中页均为第 1 页",
          all(row[0] == "1" for row in rows[1:]), str(rows[1:]))
    check("上下文包含关键词",
          all("甲方" in row[2] for row in rows[1:]), str(rows[1:]))

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "付款", "find_format": "json",
                   "find_context": 5})
check("JSON 格式完成", job.status == "done", job.error if job else "")
json_path = Path(job.output) if job and job.output else None
check("JSON 产物扩展名正确",
      bool(json_path) and json_path.suffix == ".json",
      json_path.name if json_path else "")
if json_path and json_path.is_file():
    payload = json.loads(json_path.read_text(encoding="utf-8"))
    check("JSON 命中总数为 3", payload.get("total") == 3,
          str(payload.get("total")))
    check("JSON 返回关键词列表", payload.get("keywords") == ["付款"],
          str(payload.get("keywords")))
    contexts = [hit["context"] for hit in payload.get("hits", [])]
    check("上下文字数受限",
          all(len(text) <= len("付款") + 10 for text in contexts),
          str(contexts))
    pages = sorted({hit["page"] for hit in payload.get("hits", [])})
    check("跨页命中页号正确", pages == [1, 2], str(pages))

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "甲方,验收"})
check("多关键词可完成", job.status == "done", job.error if job else "")
if job.status == "done":
    with Path(job.output).open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    mine = {row[1] for row in rows[1:]}
    check("两个关键词都有命中", mine == {"甲方", "验收"}, str(mine))

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "不存在的词"})
check("未命中时报错且不落盘",
      job.status == "failed" and "没有找到" in (job.error or ""),
      job.error if job else "")

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": ""})
check("关键词为空时报错",
      job.status == "failed" and "请填写要检索的关键词" in (job.error or ""),
      job.error if job else "")

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "甲方", "find_context": 200})
check("上下文字数超范围时报错",
      job.status == "failed" and "上下文字数需在" in (job.error or ""),
      job.error if job else "")

job = run_convert([FIND], Format("pdf-text-find", "document"),
                  {"find_text": "甲方", "find_format": "xml"})
check("格式非法时报错",
      job.status == "failed" and "只支持 csv / json" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
