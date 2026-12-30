"""PDF 删页/页面重排 + docx → 单文件 HTML 验收。

覆盖：
- 伪目标出现在 targets_for，短页序能删页、重排，输出命名正确；
- 删光、越界、缺页、重复页都给出中文报错且不残留半成品；
- docx → html 保留标题/正文/表格，图片内联为 data URI，不产生附属目录。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf as fitz  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from docx import Document  # noqa: E402
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_edit"

PREFIX = "pdfedit_test"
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


def run_convert(path: Path, target: str, preset: dict | None = None):
    jid = svc.convert([path], Format(target, DOCUMENT), preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def run_convert_many(paths: list[Path], target: str,
                     preset: dict | None = None):
    jid = svc.convert(paths, Format(target, DOCUMENT), preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def make_pdf(path: Path, pages: int = 4, prefix: str = "PAGE") -> None:
    doc = fitz.open()
    try:
        for i in range(1, pages + 1):
            page = doc.new_page(width=300, height=200)
            page.insert_text((40, 80), f"{prefix}-{i}", fontsize=24)
        doc.save(str(path))
    finally:
        doc.close()


def pdf_pages(path: Path) -> tuple[int, list[str]]:
    doc = fitz.open(str(path))
    try:
        return doc.page_count, [
            doc.load_page(i).get_text().replace("\n", "").strip()
            for i in range(doc.page_count)
        ]
    finally:
        doc.close()


def planned_outputs(stem: str, suffix: str) -> list[Path]:
    return [p for p in OUT.glob(f"{stem}-{suffix}*")]


svc = build_service()
pdf = TMP / f"{PREFIX}_四页.pdf"
make_pdf(pdf)

print("\n=== 1. 目标列表 ===")
targets = [t.ext for t in svc.targets_for(pdf)]
check("PDF 可删页", "pdf-delete" in targets, str(targets))
check("PDF 可重排", "pdf-reorder" in targets, str(targets))
check("PDF 可插入页面", "pdf-insert" in targets, str(targets))
check("PDF 可解密", "pdf-decrypt" in targets, str(targets))
check("PDF 可裁剪", "pdf-crop" in targets, str(targets))
check("PDF 可加水印", "pdf-watermark" in targets, str(targets))
check("PDF 仍可提取页码", "pdf-range" in targets, str(targets))

print("\n=== 2. 删除指定页 ===")
job = run_convert(pdf, "pdf-delete", {"pages": "2"})
check("任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 -删页.pdf", out is not None and out.name == f"{PREFIX}_四页-删页.pdf",
      str(out))
if out and out.is_file():
    count, texts = pdf_pages(out)
    check("删页后剩 3 页", count == 3, str(count))
    check("保留 1/3/4 页且顺序不变",
          texts == ["PAGE-1", "PAGE-3", "PAGE-4"], str(texts))

print("\n=== 3. 按新页序重排 ===")
job = run_convert(pdf, "pdf-reorder", {"pages": "3,1,4,2"})
check("重排任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 -重排.pdf", out is not None and out.name == f"{PREFIX}_四页-重排.pdf",
      str(out))
if out and out.is_file():
    count, texts = pdf_pages(out)
    check("重排后仍是 4 页", count == 4, str(count))
    check("页序变为 3/1/4/2",
          texts == ["PAGE-3", "PAGE-1", "PAGE-4", "PAGE-2"], str(texts))

print("\n=== 4. 失败路径：删光 / 越界 / 缺页 / 重复 ===")
bad_pdf = TMP / f"{PREFIX}_失败四页.pdf"
make_pdf(bad_pdf)
for name, target, spec, keyword in [
    ("不能删除全部页面", "pdf-delete", "1-4", "不能删除全部页面"),
    ("删页越界", "pdf-delete", "1-9", "超出范围"),
    ("重排缺页", "pdf-reorder", "1,2", "缺少"),
    ("重排重复页", "pdf-reorder", "1,1,2,3", "每页一次"),
    ("重排页码非法", "pdf-reorder", "x,y", "格式不正确"),
]:
    job = run_convert(bad_pdf, target, {"pages": spec})
    ok = job is not None and job.status == "failed" and keyword in (job.error or "")
    check(name, ok, f"{job.status if job else 'no job'} | {job.error if job else ''}")
check("失败不残留删页产物",
      planned_outputs(f"{PREFIX}_失败四页", "删页") == [],
      str(planned_outputs(f"{PREFIX}_失败四页", "删页")))
check("失败不残留重排产物",
      planned_outputs(f"{PREFIX}_失败四页", "重排") == [],
      str(planned_outputs(f"{PREFIX}_失败四页", "重排")))

print("\n=== 5. docx → 单文件 HTML ===")
docx = TMP / f"{PREFIX}_网页.docx"
png = TMP / f"{PREFIX}_图.png"
Image.new("RGB", (24, 24), (30, 90, 200)).save(png)
doc = Document()
doc.add_heading("万象网页导出", level=1)
doc.add_paragraph("这是中文正文，用来验证 HTML 编码与段落保留。")
doc.add_heading("二级标题", level=2)
table = doc.add_table(rows=2, cols=2)
table.cell(0, 0).text = "项目"
table.cell(0, 1).text = "结果"
table.cell(1, 0).text = "格式"
table.cell(1, 1).text = "HTML"
doc.add_picture(str(png))
doc.save(docx)

docx_targets = [t.ext for t in svc.targets_for(docx)]
check("docx 可转 html", "html" in docx_targets, str(docx_targets))
job = run_convert(docx, "html")
check("HTML 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
html = job.output if job else None
check("输出为同名 .html", html is not None and html.name == f"{PREFIX}_网页.html",
      str(html))
if html and html.is_file():
    text = html.read_text(encoding="utf-8")
    check("产物为完整 HTML 文档", text.lstrip().lower().startswith("<!doctype html>"),
          text[:40])
    check("保留一级标题", "<h1" in text and "万象网页导出" in text)
    check("保留二级标题", "<h2" in text and "二级标题" in text)
    check("保留中文正文", "这是中文正文" in text)
    check("保留表格", "<table" in text and "HTML" in text)
    check("图片内联为 data URI", 'src="data:image/' in text and "base64," in text)
    check("没有引用外部图片文件", "_html_" not in text)
    check("没有生成附属目录", not any(p.is_dir() and p.stem.startswith(PREFIX)
                                  for p in OUT.iterdir()))

print("\n=== 6. PDF 解密 ===")
locked = TMP / f"{PREFIX}_加密.pdf"
doc = fitz.open()
try:
    for i in range(1, 3):
        page = doc.new_page(width=300, height=200)
        page.insert_text((40, 80), f"SECRET-{i}", fontsize=20)
    doc.save(str(locked), encryption=fitz.PDF_ENCRYPT_AES_256,
             owner_pw="owner-pass", user_pw="secret-pass")
finally:
    doc.close()
probe = fitz.open(str(locked))
check("测试 PDF 确实已加密", probe.needs_pass, str(probe.needs_pass))
probe.close()

job = run_convert(locked, "pdf-decrypt")
check("缺密码时失败并提示密码",
      job is not None and job.status == "failed" and "密码" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
job = run_convert(locked, "pdf-decrypt", {"password": "wrong"})
check("错误密码被拒绝",
      job is not None and job.status == "failed" and "不正确" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
job = run_convert(locked, "pdf-decrypt", {"password": "secret-pass"})
check("正确密码解密完成",
      job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("解密输出名为 -解密.pdf",
      out is not None and out.name == f"{PREFIX}_加密-解密.pdf", str(out))
if out and out.is_file():
    clear = fitz.open(str(out))
    try:
        check("解密后不再需要密码", not clear.needs_pass, str(clear.needs_pass))
        count, texts = pdf_pages(out)
        check("解密后内容保留", count == 2 and texts == ["SECRET-1", "SECRET-2"],
              str(texts))
    finally:
        clear.close()
job = run_convert(pdf, "pdf-decrypt", {"password": "anything"})
check("未加密 PDF 明确提示无需解密",
      job is not None and job.status == "failed" and "无需解密" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")

print("\n=== 7. PDF 按毫米边距裁剪 ===")
job = run_convert(pdf, "pdf-crop", {"crop": "10"})
check("裁剪任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("裁剪输出名为 -裁剪.pdf",
      out is not None and out.name == f"{PREFIX}_四页-裁剪.pdf", str(out))
if out and out.is_file():
    doc = fitz.open(str(out))
    try:
        rect = doc.load_page(0).rect
        mm = 72 / 25.4
        check("裁剪后宽度减少 20mm", abs(rect.width - (300 - 20 * mm)) < 0.6,
              f"{rect.width:.2f}")
        check("裁剪后高度减少 20mm", abs(rect.height - (200 - 20 * mm)) < 0.6,
              f"{rect.height:.2f}")
        check("裁剪后页数不变", doc.page_count == 4, str(doc.page_count))
    finally:
        doc.close()

job = run_convert(pdf, "pdf-crop", {"crop": "10,20,5,15"})
check("四边不同边距裁剪完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
if job and job.output and job.output.is_file():
    doc = fitz.open(str(job.output))
    try:
        rect = doc.load_page(0).rect
        mm = 72 / 25.4
        check("上右下左边距按顺序生效",
              abs(rect.width - (300 - 35 * mm)) < 0.6
              and abs(rect.height - (200 - 15 * mm)) < 0.6,
              f"{rect.width:.2f} x {rect.height:.2f}")
    finally:
        doc.close()
for name, spec, keyword in [
    ("裁剪边距全为 0 被拒绝", "0,0,0,0", "不能全为 0"),
    ("裁剪边距格式错误", "10,foo", "必须是数字"),
    ("裁剪边距过大被拒绝", "60", "没有有效内容"),
]:
    job = run_convert(pdf, "pdf-crop", {"crop": spec})
    check(name, job is not None and job.status == "failed"
          and keyword in (job.error or ""),
          f"{job.status if job else 'no job'} | {job.error if job else ''}")

print("\n=== 8. PDF 文字水印 ===")
job = run_convert(pdf, "pdf-watermark", {"watermark": "内部资料 请勿外传"})
check("水印任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("水印输出名为 -水印.pdf",
      out is not None and out.name == f"{PREFIX}_四页-水印.pdf", str(out))
if out and out.is_file():
    count, texts = pdf_pages(out)
    check("水印不改变页数", count == 4, str(count))
    check("每页都带水印文字",
          all("内部资料 请勿外传" in text for text in texts), str(texts))
job = run_convert(pdf, "pdf-watermark", {"watermark": "   "})
check("空水印文字被拒绝",
      job is not None and job.status == "failed" and "水印文字" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
job = run_convert(locked, "pdf-watermark", {"watermark": "秘密"})
check("加密 PDF 加水印前提示先解密",
      job is not None and job.status == "failed" and "先解密" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")

print("\n=== 9. PDF 插入其他 PDF 页面 ===")
extra = TMP / f"{PREFIX}_附页.pdf"
make_pdf(extra, pages=2, prefix="INS")

job = run_convert_many([pdf, extra], "pdf-insert", {"at": "2"})
check("插入任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("插入输出名为 -插入.pdf",
      out is not None and out.name == f"{PREFIX}_四页-插入.pdf", str(out))
if out and out.is_file():
    count, texts = pdf_pages(out)
    check("插入后共 6 页", count == 6, str(count))
    check("插入到第 2 页之后",
          texts == ["PAGE-1", "PAGE-2", "INS-1", "INS-2", "PAGE-3", "PAGE-4"],
          str(texts))

job = run_convert_many([pdf, extra], "pdf-insert", {"at": "0"})
check("插入最前完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
if job and job.output and job.output.is_file():
    count, texts = pdf_pages(job.output)
    check("插入最前页序正确",
          count == 6 and texts[:2] == ["INS-1", "INS-2"]
          and texts[2:] == ["PAGE-1", "PAGE-2", "PAGE-3", "PAGE-4"], str(texts))

job = run_convert_many([pdf, extra], "pdf-insert")
check("留空插入到末尾完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
if job and job.output and job.output.is_file():
    count, texts = pdf_pages(job.output)
    check("末尾插入页序正确",
          count == 6 and texts[-2:] == ["INS-1", "INS-2"]
          and texts[:4] == ["PAGE-1", "PAGE-2", "PAGE-3", "PAGE-4"], str(texts))

for name, sources, at, keyword in [
    ("插入位置越界被拒绝", [pdf, extra], "9", "超出范围"),
    ("插入位置非法被拒绝", [pdf, extra], "x", "必须是整数"),
    ("只给一个 PDF 时被拒绝", [pdf], None, "至少需要 2 个"),
]:
    job = run_convert_many(sources, "pdf-insert",
                           {"at": at} if at is not None else None)
    check(name, job is not None and job.status == "failed"
          and keyword in (job.error or ""),
          f"{job.status if job else 'no job'} | {job.error if job else ''}")
job = run_convert_many([pdf, locked], "pdf-insert", {"at": "1"})
check("加密附页被拒绝",
      job is not None and job.status == "failed" and "已加密" in (job.error or ""),
      f"{job.status if job else 'no job'} | {job.error if job else ''}")

print(f"\n结果：{passed} 项通过，{failed} 项失败")
if failed:
    raise SystemExit(1)
