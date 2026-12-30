"""PDF 发布辅助验收：加页码 / 写书签 / 加密权限 / 多页拼版。

覆盖：
- pdf-pagenum：默认与自定义位置、格式占位、起始页码、页范围、参数校验；
- pdf-toc：JSON 文本与文件两种来源、层级跳级与页码越界拒绝；
- pdf-encrypt：用户/所有者密码、权限位、未给密码与未知权限拒绝；
- pdf-nup：2/4/9 页拼版的页数与纸张方向、页间距与参数校验。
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

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_publish"

PREFIX = "pdfpublish_test"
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


def page_texts(path: Path) -> list[str]:
    doc = pymupdf.open(path)
    try:
        return [page.get_text() for page in doc]
    finally:
        doc.close()


SRC = TMP / f"{PREFIX}_五页.pdf"
doc = pymupdf.open()
for index in range(5):
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 120), f"第 {index + 1} 页正文", fontname="china-s",
                     fontsize=16)
doc.save(SRC)
doc.close()

print("\n=== 1. pdf-pagenum ===")
targets = [t.ext for t in svc.targets_for(SRC)]
check("PDF 目标含四条新工具",
      all(e in targets for e in ("pdf-pagenum", "pdf-toc", "pdf-encrypt",
                                 "pdf-nup")), str(targets))

job = run_convert([SRC], Format("pdf-pagenum", "document"))
check("pdf-pagenum 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -页码", Path(job.output).name.endswith("-页码.pdf"),
      Path(job.output).name)
texts = page_texts(Path(job.output))
check("每页都有默认页码",
      len(texts) == 5 and all(f"{i + 1} / 5" in texts[i] for i in range(5)),
      str(texts)[:200])
check("页码在底部居中",
      all(200 < pymupdf.open(job.output)[i].get_text("dict")["blocks"][-1]
          ["lines"][-1]["spans"][-1]["bbox"][0] < 400 for i in range(5)),
      "位置异常")

job = run_convert(
    [SRC], Format("pdf-pagenum", "document"),
    preset={"pagenum_at": "top-left", "pagenum_start": 10,
            "pagenum_format": "第 {n} 页（共 {total} 页）", "pages": "2-3"},
)
texts = page_texts(Path(job.output))
check("起始页码与自定义格式生效",
      "第 10 页（共 5 页）" in texts[1] and "第 11 页（共 5 页）" in texts[2],
      str(texts)[:200])
check("页范围外的页面不加页码",
      "（共" not in texts[0] and "（共" not in texts[4], str(texts)[0])
doc = pymupdf.open(job.output)
span = [s for b in doc[1].get_text("dict")["blocks"] if "lines" in b
        for line in b["lines"] for s in line["spans"]][-1]
check("top-left 靠左上角",
      span["bbox"][0] < 120 and span["bbox"][1] < 80, str(span["bbox"]))
doc.close()

for name, preset, expect in [
    ("格式缺少 {n}", {"pagenum_format": "第 X 页"}, "{n}"),
    ("位置不支持", {"pagenum_at": "middle"}, "页码位置不支持"),
    ("字号过大", {"pagenum_size": 60}, "6-36"),
    ("起始页码为负", {"pagenum_start": -1}, "0-100000"),
]:
    job = run_convert([SRC], Format("pdf-pagenum", "document"), preset=preset)
    check(name, job.status == "failed" and expect in (job.error or ""),
          f"{job.status} {job.error}")

print("\n=== 2. pdf-toc ===")
toc = [[1, "第一章 概述", 1], [2, "1.1 背景", 2], [1, "第二章 细节", 3]]
job = run_convert([SRC], Format("pdf-toc", "document"),
                  preset={"toc": json.dumps(toc, ensure_ascii=False)})
check("pdf-toc 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -书签", Path(job.output).name.endswith("-书签.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
check("书签内容可读回", doc.get_toc() == toc, str(doc.get_toc()))
doc.close()

toc_file = TMP / f"{PREFIX}_toc.json"
toc_file.write_text(json.dumps([[1, "唯一一章", 5]], ensure_ascii=False),
                    encoding="utf-8")
job = run_convert([SRC], Format("pdf-toc", "document"),
                  preset={"toc": str(toc_file)})
doc = pymupdf.open(job.output) if job.status == "done" else None
check("书签清单支持文件路径",
      bool(doc) and doc.get_toc() == [[1, "唯一一章", 5]],
      str(doc.get_toc() if doc else job.error))
if doc:
    doc.close()

job = run_convert([SRC], Format("pdf-toc", "document"),
                  preset={"toc": "[[1,\"甲\",1],[3,\"跳级\",2]]"})
check("书签跳级被拒绝",
      job.status == "failed" and "跳级" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([SRC], Format("pdf-toc", "document"),
                  preset={"toc": "[[1,\"越界\",9]]"})
check("书签页码越界被拒绝",
      job.status == "failed" and "超出范围" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([SRC], Format("pdf-toc", "document"), preset={"toc": "[]"})
check("空书签清单被拒绝",
      job.status == "failed" and "非空数组" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([SRC], Format("pdf-toc", "document"), preset={"toc": "[oops"})
check("非法 JSON 被拒绝",
      job.status == "failed" and "JSON" in (job.error or ""),
      f"{job.status} {job.error}")

print("\n=== 3. pdf-encrypt ===")
job = run_convert(
    [SRC], Format("pdf-encrypt", "document"),
    preset={"pdf_user_password": "1234", "pdf_owner_password": "owner999",
            "pdf_permissions": "print,copy"},
)
check("pdf-encrypt 完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -加密", Path(job.output).name.endswith("-加密.pdf"),
      Path(job.output).name)
enc = pymupdf.open(job.output)
check("打开需要密码", enc.needs_pass == 1 and enc.is_encrypted, str(enc.needs_pass))
check("错误密码打不开", enc.authenticate("0000") == 0)
enc = pymupdf.open(job.output)
mode = enc.authenticate("1234")
check("用户密码可打开", mode > 0, str(mode))
check("权限位只放行打印与复制",
      bool(enc.permissions & 4) and bool(enc.permissions & 16)
      and not bool(enc.permissions & 8), str(enc.permissions))
enc.close()

job = run_convert([SRC], Format("pdf-encrypt", "document"),
                  preset={"pdf_user_password": "only-user"})
enc = pymupdf.open(job.output) if job.status == "done" else None
check("只给用户密码也能加密",
      bool(enc) and enc.needs_pass == 1 and enc.authenticate("only-user") > 0,
      str(job.error))
if enc:
    enc.close()

encrypted_for_reuse = Path(job.output)
job = run_convert([encrypted_for_reuse], Format("pdf-encrypt", "document"),
                  preset={"pdf_user_password": "x"})
check("已加密文件拒绝二次加密",
      job.status == "failed" and "已加密" in (job.error or ""),
      f"{job.status} {job.error}")

for name, preset, expect in [
    ("未给密码被拒绝", {}, "至少提供一个密码"),
    ("未知权限被拒绝", {"pdf_user_password": "1", "pdf_permissions": "fly"},
     "不认识的权限"),
    ("权限列表为空被拒绝", {"pdf_user_password": "1", "pdf_permissions": " , "},
     "权限列表为空"),
]:
    job = run_convert([SRC], Format("pdf-encrypt", "document"), preset=preset)
    check(name, job.status == "failed" and expect in (job.error or ""),
          f"{job.status} {job.error}")

print("\n=== 4. pdf-nup ===")
job = run_convert([SRC], Format("pdf-nup", "document"),
                  preset={"nup": 2, "nup_gap": 5})
check("2 页一版完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} {job.error if job else ''}")
check("产物名带 -拼版", Path(job.output).name.endswith("-拼版.pdf"),
      Path(job.output).name)
doc = pymupdf.open(job.output)
check("5 页 2 版共 3 张",
      doc.page_count == 3, str(doc.page_count))
check("2 版横向 A4",
      abs(doc[0].rect.width - 842) < 1 and abs(doc[0].rect.height - 595) < 1,
      str(doc[0].rect))
pix = doc[0].get_pixmap(dpi=40)
dark = sum(1 for v in pix.samples if v < 250)
check("拼版页面有内容", dark > 50, str(dark))
doc.close()

for nup_value, expect_pages, expect_size in [
    (4, 2, (595, 842)),
    (9, 1, (595, 842)),
]:
    job = run_convert([SRC], Format("pdf-nup", "document"),
                      preset={"nup": nup_value})
    doc = pymupdf.open(job.output) if job.status == "done" else None
    check(f"{nup_value} 页一版：页数与纸张",
          bool(doc) and doc.page_count == expect_pages
          and abs(doc[0].rect.width - expect_size[0]) < 1
          and abs(doc[0].rect.height - expect_size[1]) < 1,
          f"{job.error if not doc else doc.page_count} {doc[0].rect if doc else ''}")
    if doc:
        doc.close()

job = run_convert([SRC], Format("pdf-nup", "document"),
                  preset={"nup": 3})
check("每版 3 页被拒绝",
      job.status == "failed" and "2 / 4 / 6 / 9" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([SRC], Format("pdf-nup", "document"),
                  preset={"nup": 2, "nup_gap": 50})
check("页间距过大被拒绝",
      job.status == "failed" and "0-30" in (job.error or ""),
      f"{job.status} {job.error}")

job = run_convert([SRC], Format("pdf-nup", "document"),
                  preset={"nup": 2, "nup_paper": "b5"})
check("纸张不支持被拒绝",
      job.status == "failed" and "a4 / a3 / letter" in (job.error or ""),
      f"{job.status} {job.error}")

print(f"\n结果：通过 {passed}，失败 {failed}")
if failed:
    raise SystemExit(1)
