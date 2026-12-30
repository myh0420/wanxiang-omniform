"""PDF 工具箱验收：pdf-info / pdf-metadata / pdf-stamp。

覆盖：
- pdf-info：页数、首页尺寸、元数据、书签、附件、是否可填、文字层抽样；
- pdf-metadata：白名单键写入、未指定键保留、过长/换行/未知键拒绝；
- pdf-stamp：文字与图片盖章、透明度、页范围、越界钳制、参数校验。
"""
from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image, ImageDraw  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_tools"

PREFIX = "pdftools_test"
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


def txt(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


A4_W, A4_H = 595.0, 842.0
MARGIN = 15 / 25.4 * 72


# 夹具：3 页带文字、书签、主题的 PDF
src = TMP / f"{PREFIX}_样本.pdf"
doc = pymupdf.open()
for index in range(3):
    page = doc.new_page(width=A4_W, height=A4_H)
    page.insert_text((72, 120), f"第 {index + 1} 页正文", fontname="china-s",
                     fontsize=14)
doc.set_toc([[1, "第一章 概述", 1], [1, "第二章 细节", 2]])
doc.set_metadata({"title": "原题", "subject": "原始主题", "author": "原作者"})
doc.save(src)
doc.close()

seal = TMP / "seal.png"
img = Image.new("RGBA", (400, 160), (0, 0, 0, 0))
draw = ImageDraw.Draw(img)
draw.ellipse((10, 10, 150, 150), outline=(200, 30, 40, 255), width=8)
img.save(seal)

print("\n=== 1. pdf-info ===")
targets = [t.ext for t in svc.targets_for(src)]
check("PDF 目标含三条新工具",
      all(e in targets for e in ("pdf-info", "pdf-metadata", "pdf-stamp")),
      str(targets))

job = run_convert([src], Format("pdf-info", "document"))
check("pdf-info 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
info = json.loads(txt(Path(job.output))) if job and job.status == "done" else {}
check("产物名带 -PDF信息", Path(job.output).name.endswith("-PDF信息.json"),
      Path(job.output).name)
check("页数正确", info.get("pages") == 3, str(info.get("pages")))
check("首页尺寸为 A4",
      abs(info.get("page_size", {}).get("width_pt", 0) - A4_W) < 0.5
      and abs(info.get("page_size", {}).get("height_pt", 0) - A4_H) < 0.5,
      str(info.get("page_size")))
check("毫米尺寸换算正确",
      info.get("page_size", {}).get("width_mm") == 209.9
      and info.get("page_size", {}).get("height_mm") == 297.0,
      str(info.get("page_size")))
check("书签数量与标题", info.get("bookmarks") == 2
      and info.get("outline_titles") == ["第一章 概述", "第二章 细节"],
      str(info.get("outline_titles")))
check("元数据读回", info.get("metadata", {}).get("title") == "原题"
      and info.get("metadata", {}).get("subject") == "原始主题",
      str(info.get("metadata")))
check("有文字层", info.get("has_text") is True
      and info.get("text_sampled_pages") == 3,
      f"{info.get('has_text')} {info.get('text_sampled_pages')}")
check("无表单 / 无附件 / 未加密",
      info.get("has_form") is False and info.get("attachments") == []
      and info.get("encrypted") is False, str(info))

scanned = TMP / f"{PREFIX}_空页.pdf"
doc = pymupdf.open()
doc.new_page(width=A4_W, height=A4_H)
doc.save(scanned)
doc.close()
job = run_convert([scanned], Format("pdf-info", "document"))
info2 = json.loads(txt(Path(job.output))) if job and job.status == "done" else {}
check("空白页判定无文字层", info2.get("has_text") is False,
      str(info2.get("has_text")))

print("\n=== 2. pdf-metadata ===")
job = run_convert(
    [src], Format("pdf-metadata", "document"),
    preset={"meta": ["title=季度报告", "author=张三", "keywords=财务,汇总"]},
)
check("pdf-metadata 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -元数据", Path(job.output).name.endswith("-元数据.pdf"),
      Path(job.output).name)
meta = pymupdf.open(job.output).metadata if job and job.status == "done" else {}
check("指定键写入成功",
      meta.get("title") == "季度报告" and meta.get("author") == "张三"
      and meta.get("keywords") == "财务,汇总", str(meta))
check("未指定键保留原值", meta.get("subject") == "原始主题",
      str(meta.get("subject")))

job = run_convert(
    [src], Format("pdf-metadata", "document"),
    preset={"meta": "title=单行写法\nauthor=李四"},
)
meta = pymupdf.open(job.output).metadata if job and job.status == "done" else {}
check("换行拼接写法可用",
      meta.get("title") == "单行写法" and meta.get("author") == "李四",
      f"{job.status if job else ''} {meta}")

job = run_convert([src], Format("pdf-metadata", "document"),
                  preset={"meta": ["format=PDF 2.0"]})
check("未知键被拒绝",
      job.status == "failed" and "不支持的元数据键" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([src], Format("pdf-metadata", "document"),
                  preset={"meta": ["title=第一行\n第二行"]})
check("换行值被拒绝",
      job.status == "failed" and "不能包含换行" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([src], Format("pdf-metadata", "document"),
                  preset={"meta": ["title=" + "长" * 501]})
check("超长值被拒绝",
      job.status == "failed" and "过长" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([src], Format("pdf-metadata", "document"), preset={})
check("未指定键时报错",
      job.status == "failed" and "没有要写入的元数据" in (job.error or ""),
      f"{job.status} {job.error}")

print("\n=== 3. pdf-stamp 文字 ===")
job = run_convert([src], Format("pdf-stamp", "document"),
                  preset={"stamp_text": "已审阅"})
check("pdf-stamp 文字完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -盖章", Path(job.output).name.endswith("-盖章.pdf"),
      Path(job.output).name)
out_doc = pymupdf.open(job.output)
spans = [(s["text"], s["bbox"])
         for pg in out_doc for b in pg.get_text("dict")["blocks"]
         if "lines" in b for line in b["lines"] for s in line["spans"]
         if s["text"].strip() == "已审阅"]
check("每页都盖章文字", len(spans) == 3, str(len(spans)))
if spans:
    bbox = spans[0][1]
    check("文字右对齐到 15mm 边距",
          abs(bbox[2] - (A4_W - MARGIN)) < 1.0, str(bbox))
    check("文字完整落在页面内",
          bbox[0] > 0 and bbox[3] < A4_H, str(bbox))
out_doc.close()

job = run_convert([src], Format("pdf-stamp", "document"),
                  preset={"stamp_text": "仅第二页", "pages": "2"})
out_doc = pymupdf.open(job.output)
counts = [len([s for b in pg.get_text("dict")["blocks"] if "lines" in b
               for line in b["lines"] for s in line["spans"]
               if s["text"].strip() == "仅第二页"]) for pg in out_doc]
check("页范围只盖第 2 页", counts == [0, 1, 0], str(counts))
out_doc.close()

job = run_convert([src], Format("pdf-stamp", "document"),
                  preset={"stamp_text": "已审阅", "stamp_at": "500,800"})
out_doc = pymupdf.open(job.output)
box = [s["bbox"] for b in out_doc[0].get_text("dict")["blocks"]
       if "lines" in b for line in b["lines"] for s in line["spans"]
       if s["text"].strip() == "已审阅"]
check("越界位置向内钳制",
      bool(box) and box[0][2] <= A4_W - MARGIN + 1
      and box[0][3] <= A4_H - MARGIN + 1, str(box))
out_doc.close()

print("\n=== 4. pdf-stamp 图片 ===")
job = run_convert(
    [src], Format("pdf-stamp", "document"),
    preset={"stamp_image": str(seal), "stamp_text": "已审阅",
            "stamp_width": 40, "stamp_opacity": 80},
)
check("图片+文字盖章完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
out_doc = pymupdf.open(job.output)
page = out_doc[0]
pics = page.get_image_info()
check("每页插入 1 张图", len(pics) == 1, str(len(pics)))
if pics:
    x0, y0, x1, y1 = pics[0]["bbox"]
    width_pt = x1 - x0
    check("盖章宽度约 40mm", abs(width_pt - 40 / 25.4 * 72) < 1.5,
          f"{width_pt:.1f}")
    check("保持原图宽高比",
          abs((y1 - y0) / width_pt - 160 / 400) < 0.02,
          f"{(y1 - y0) / width_pt:.3f}")
    check("图片在页边距内",
          x0 >= MARGIN - 1 and x1 <= A4_W - MARGIN + 1
          and y1 <= A4_H - MARGIN + 1, str(pics[0]["bbox"]))
texts = [s["text"] for b in page.get_text("dict")["blocks"] if "lines" in b
         for line in b["lines"] for s in line["spans"]]
check("文字在图片上方一起盖章", "已审阅" in texts, str(texts))
out_doc.close()

job = run_convert([src], Format("pdf-stamp", "document"),
                  preset={"stamp_image": str(seal), "stamp_width": 5})
out_doc = pymupdf.open(job.output)
pics = out_doc[0].get_image_info()
check("小尺寸 5mm 可用", bool(pics) and (pics[0]["bbox"][2]
                                       - pics[0]["bbox"][0]) < 20,
      str(pics[:1]))
out_doc.close()

print("\n=== 5. pdf-stamp 参数校验 ===")
cases = [
    ("缺图也缺字",
     {}, "请提供签名图片"),
    ("宽度过小", {"stamp_text": "x", "stamp_width": 2}, "5-300"),
    ("宽度过大", {"stamp_text": "x", "stamp_width": 500}, "5-300"),
    ("不透明度为 0", {"stamp_text": "x", "stamp_opacity": 0}, "1-100"),
    ("图片不存在",
     {"stamp_image": str(TMP / "nope.png")}, "找不到签名图片"),
    ("图片格式不支持",
     {"stamp_image": str(TMP / "seal.gif")}, "只支持"),
    ("位置写法错误", {"stamp_text": "x", "stamp_at": "10"}, "左,上"),
    ("文字过长", {"stamp_text": "字" * 101}, "100 字以内"),
]
(TMP / "seal.gif").write_bytes(seal.read_bytes())
for name, preset, expect in cases:
    job = run_convert([src], Format("pdf-stamp", "document"), preset=preset)
    check(name,
          job.status == "failed" and expect in (job.error or ""),
          f"{job.status} {job.error}")

print(f"\n结果：通过 {passed}，失败 {failed}")
if failed:
    raise SystemExit(1)
