"""PDF 合规与清理验收：关键词涂黑 / 表单值导出 / 删空白页 / 清元数据。

覆盖：
- pdf-redact：中英文关键词真删除、页码限定、底色、未命中与参数校验；
- pdf-forms-export：字段名/类型/值/必填只读导出，非表单文件报错；
- pdf-clean-blank：删掉纯白页且保留正文页，无空白页与全空白等情况；
- pdf-metadata-strip：文档信息字典与 XMP 双清，本来没有元数据时报错。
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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_security"

PREFIX = "pdfsec_test"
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


def make_pdf(path: Path, count: int) -> None:
    doc = pymupdf.open()
    for index in range(count):
        page = doc.new_page(width=500, height=700)
        page.insert_text((60, 90), f"P{index + 1}", fontsize=16)
    doc.save(path)
    doc.close()


print("\n=== 1. pdf-redact ===")
SEC = TMP / f"{PREFIX}_待涂黑.pdf"
doc = pymupdf.open()
for _ in range(2):
    page = doc.new_page(width=500, height=700)
    page.insert_text((50, 80), "公开内容 PUBLIC", fontsize=14,
                     fontname="china-s")
    page.insert_text((50, 120), "SECRET-CODE 机密", fontsize=14,
                     fontname="china-s")
doc.save(SEC)
doc.close()

targets = [t.ext for t in svc.targets_for(SEC)]
check("PDF 目标含四个合规工具",
      all(e in targets for e in ("pdf-redact", "pdf-forms-export",
                                 "pdf-clean-blank", "pdf-metadata-strip")),
      str(targets))

job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "SECRET-CODE,机密"})
check("pdf-redact 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
red_path = Path(job.output) if job and job.output else None
check("产物名带 -涂黑",
      bool(red_path) and red_path.name.endswith("-涂黑.pdf"),
      red_path.name if red_path else "")
if red_path and red_path.is_file():
    doc = pymupdf.open(red_path)
    texts = [page.get_text() for page in doc]
    draws = [len(page.get_drawings()) for page in doc]
    doc.close()
    joined = "".join(texts)
    check("英文关键词已被真删除", "SECRET" not in joined, joined)
    check("中文关键词已被真删除", "机密" not in joined, joined)
    check("非命中内容保留", "公开内容" in joined, joined)
    check("覆盖块已绘制", all(count >= 1 for count in draws), str(draws))

job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "SECRET-CODE", "redact_pages": "2"})
check("限定第 2 页也能完成", job.status == "done", job.error if job else "")
if job.status == "done":
    doc = pymupdf.open(Path(job.output))
    first, second = doc[0].get_text(), doc[1].get_text()
    doc.close()
    check("第 1 页保留关键词", "SECRET" in first, first)
    check("第 2 页关键词被删", "SECRET" not in second, second)

job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "不存在的词"})
check("未命中关键词时报错且不落盘",
      job.status == "failed" and "没有找到" in (job.error or ""),
      job.error if job else "")
job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "   "})
check("空关键词被拒绝",
      job.status == "failed" and "请填写" in (job.error or ""),
      job.error if job else "")
job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "SECRET", "redact_fill": "pink"})
check("未知底色被拒绝",
      job.status == "failed" and "black" in (job.error or ""),
      job.error if job else "")
job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": "SECRET", "redact_pages": "9"})
check("页码越界被拒绝",
      job.status == "failed" and "超出范围" in (job.error or ""),
      job.error if job else "")
job = run_convert([SEC], Format("pdf-redact", "document"),
                  {"redact_text": ",".join(f"k{i}" for i in range(60))})
check("关键词过多被拒绝",
      job.status == "failed" and "50" in (job.error or ""),
      job.error if job else "")

print("\n=== 2. pdf-forms-export ===")
FORM = TMP / f"{PREFIX}_表单.pdf"
doc = pymupdf.open()
page = doc.new_page(width=500, height=700)
page.insert_text((50, 60), "申请单", fontsize=16, fontname="china-s")
text_widget = pymupdf.Widget()
text_widget.field_name = "姓名"
text_widget.field_type = pymupdf.PDF_WIDGET_TYPE_TEXT
text_widget.field_value = "张三"
text_widget.rect = pymupdf.Rect(50, 90, 250, 115)
text_widget.field_flags = 2                      # 必填
page.add_widget(text_widget)
check_widget = pymupdf.Widget()
check_widget.field_name = "同意"
check_widget.field_type = pymupdf.PDF_WIDGET_TYPE_CHECKBOX
check_widget.field_value = True
check_widget.rect = pymupdf.Rect(50, 130, 70, 150)
page.add_widget(check_widget)
doc.save(FORM)
doc.close()

job = run_convert([FORM], Format("pdf-forms-export", "document"))
check("pdf-forms-export 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
csv_path = Path(job.output) if job and job.output else None
check("产物为 CSV 且名带 -表单值",
      bool(csv_path) and csv_path.name.endswith("-表单值.csv"),
      csv_path.name if csv_path else "")
if csv_path and csv_path.is_file():
    with csv_path.open(encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    header, body = rows[0], rows[1:]
    check("表头字段齐全",
          header[:5] == ["页", "字段名", "类型", "当前值", "备选值"], str(header))
    names = {row[1]: row for row in body}
    check("两个字段都导出", set(names) == {"姓名", "同意"}, str(sorted(names)))
    check("文本字段值与类型正确",
          names["姓名"][2] == "Text" and names["姓名"][3] == "张三",
          str(names.get("姓名")))
    check("必填标记正确", names["姓名"][5] == "是", str(names.get("姓名")))
    check("复选框也导出", names["同意"][2] == "CheckBox",
          str(names.get("同意")))

PLAIN = TMP / f"{PREFIX}_无表单.pdf"
make_pdf(PLAIN, 2)
job = run_convert([PLAIN], Format("pdf-forms-export", "document"))
check("非表单文件明确报错",
      job.status == "failed" and "没有 AcroForm" in (job.error or ""),
      job.error if job else "")

print("\n=== 3. pdf-clean-blank ===")
BAL = TMP / f"{PREFIX}_含空白.pdf"
doc = pymupdf.open()
doc.new_page(width=500, height=700).insert_text((60, 90), "首页正文", fontsize=16,
                                                fontname="china-s")
doc.new_page(width=500, height=700)              # 纯白
doc.new_page(width=500, height=700).insert_text((60, 90), "第三页正文",
                                                fontsize=16, fontname="china-s")
doc.save(BAL)
doc.close()

job = run_convert([BAL], Format("pdf-clean-blank", "document"))
check("pdf-clean-blank 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
clean_path = Path(job.output) if job and job.output else None
check("产物名带 -去空白页",
      bool(clean_path) and clean_path.name.endswith("-去空白页.pdf"),
      clean_path.name if clean_path else "")
if clean_path and clean_path.is_file():
    doc = pymupdf.open(clean_path)
    texts = [page.get_text().strip() for page in doc]
    doc.close()
    check("空白页被删掉", len(texts) == 2, str(texts))
    check("正文页顺序不变",
          "首页正文" in texts[0] and "第三页正文" in texts[1], str(texts))

job = run_convert([PLAIN], Format("pdf-clean-blank", "document"))
check("没有空白页时明确报错",
      job.status == "failed" and "没有发现" in (job.error or ""),
      job.error if job else "")
job = run_convert([BAL], Format("pdf-clean-blank", "document"),
                  {"blank_threshold": 0})
check("白度阈值 0 被拒绝",
      job.status == "failed" and "1-255" in (job.error or ""),
      job.error if job else "")
job = run_convert([BAL], Format("pdf-clean-blank", "document"),
                  {"blank_threshold": "abc"})
check("白度阈值非数字被拒绝",
      job.status == "failed" and "整数" in (job.error or ""),
      job.error if job else "")

ALLBLANK = TMP / f"{PREFIX}_全空白.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=560)
doc.new_page(width=400, height=560)
doc.save(ALLBLANK)
doc.close()
job = run_convert([ALLBLANK], Format("pdf-clean-blank", "document"))
check("全部空白时明确报错",
      job.status == "failed" and "所有页面都是空白" in (job.error or ""),
      job.error if job else "")

print("\n=== 4. pdf-metadata-strip ===")
META = TMP / f"{PREFIX}_带元数据.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=560).insert_text((40, 60), "META", fontsize=14)
doc.set_metadata({"title": "内部草稿", "author": "张三",
                  "creator": "OmniForm", "producer": "PyMuPDF"})
doc.set_xml_metadata(
    "<x:xmpmeta xmlns:x='adobe:ns:meta/'><rdf:RDF "
    "xmlns:rdf='http://www.w3.org/1999/02/22-rdf-syntax-ns#'>"
    "<rdf:Description rdf:about=''><dc:creator xmlns:dc="
    "'http://purl.org/dc/elements/1.1/'>secret</dc:creator>"
    "</rdf:Description></rdf:RDF></x:xmpmeta>")
doc.save(META)
doc.close()

job = run_convert([META], Format("pdf-metadata-strip", "document"))
check("pdf-metadata-strip 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
strip_path = Path(job.output) if job and job.output else None
check("产物名带 -清元数据",
      bool(strip_path) and strip_path.name.endswith("-清元数据.pdf"),
      strip_path.name if strip_path else "")
if strip_path and strip_path.is_file():
    doc = pymupdf.open(strip_path)
    meta = {k: v for k, v in (doc.metadata or {}).items()
            if v and k not in ("format", "encryption")}
    xmp = doc.get_xml_metadata()
    text = doc[0].get_text()
    doc.close()
    check("文档信息字典已清空", meta == {}, str(meta))
    check("XMP 已清空", not xmp.strip(), xmp[:60])
    check("页面内容未受影响", "META" in text, text)

job = run_convert([PLAIN], Format("pdf-metadata-strip", "document"))
check("没有元数据时明确报错",
      job.status == "failed" and "没有可清除" in (job.error or ""),
      job.error if job else "")

print(f"\n结果：通过 {passed}，失败 {failed}")
sys.exit(1 if failed else 0)
