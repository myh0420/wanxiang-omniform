"""演示文稿逐页转图验收：PPTX → PNG/JPG，以及 ODP（若本机有 LibreOffice）。

用 python-pptx 生成两页真实 PPTX，避免只测目标列表；ODP 由 LibreOffice
从同一份 PPTX 转出，确保 ODP 分支也走真实文件。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import pymupdf as fitz  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402
from infrastructure.engines.manager import find_soffice  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_slides"

PREFIX = "slides_test_"

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.is_file():
        p.unlink()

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


def convert(source: Path, target: str):
    jid = svc.convert_one(source, Format(target, DOCUMENT))
    svc.wait_all()
    return svc.status(jid)


def make_pptx(path: Path, pages: int = 2) -> None:
    from pptx import Presentation
    from pptx.util import Inches, Pt

    prs = Presentation()
    for i in range(1, pages + 1):
        slide = prs.slides.add_slide(prs.slide_layouts[6])
        box = slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(2))
        box.text_frame.text = f"第 {i} 页 标题"
        box.text_frame.paragraphs[0].runs[0].font.size = Pt(32)
    prs.save(path)


def page_images(output: Path | None, ext: str) -> list[Path]:
    if output is None or not output.is_dir():
        return []
    return sorted(output.glob(f"*-p*.{ext}"))


pptx = TMP / f"{PREFIX}演示 文稿.pptx"
make_pptx(pptx)

targets = {t.ext for t in svc.targets_for(pptx)}
check("PPTX 目标含逐页 PNG/JPG",
      {"slides-png", "slides-jpg"} <= targets, str(targets))

print("=== 1. PPTX → 逐页 PNG ===")
job = convert(pptx, "slides-png")
check("PPTX → PNG 成功", job is not None and job.status == "done",
      job.error if job else "no job")
if job is not None and job.status == "done":
    pngs = page_images(job.output, "png")
    check("输出为目录", job.output is not None and job.output.is_dir(),
          str(job.output))
    check("页数与幻灯片一致（2 页）", len(pngs) == 2,
          str([p.name for p in pngs]))
    check("页码命名从 p01 开始",
          [p.name for p in pngs][:2] == [
              f"{pptx.stem}-p01.png", f"{pptx.stem}-p02.png"
          ], str([p.name for p in pngs]))
    check("PNG 文件非空且签名正确",
          all(p.stat().st_size > 0 and p.read_bytes()[:8]
              == b"\x89PNG\r\n\x1a\n" for p in pngs),
          "")

print("=== 2. PPTX → 逐页 JPG ===")
job = convert(pptx, "slides-jpg")
check("PPTX → JPG 成功", job is not None and job.status == "done",
      job.error if job else "no job")
if job is not None and job.status == "done":
    jpgs = page_images(job.output, "jpg")
    check("JPG 页数为 2", len(jpgs) == 2, str([p.name for p in jpgs]))
    check("JPG 文件非空且签名正确",
          all(p.stat().st_size > 0 and p.read_bytes()[:3] == b"\xff\xd8\xff"
              for p in jpgs), "")
    check("JPG 输出目录与 PNG 分开",
          all(p.parent != OUT / f"{pptx.stem}-幻灯片" for p in jpgs),
          str(jpgs[0].parent if jpgs else ""))

print("=== 3. ODP → 逐页 JPG ===")
soffice = find_soffice()
if soffice:
    proc = subprocess.run(
        [soffice, "--headless", "--convert-to", "odp",
         "--outdir", str(TMP), str(pptx)],
        capture_output=True, text=True, timeout=180,
    )
    odp = TMP / f"{pptx.stem}.odp"
    if odp.exists():
        check("ODP 目标含逐页 JPG",
              "slides-jpg" in {t.ext for t in svc.targets_for(odp)},
              str(svc.targets_for(odp)))
        job = convert(odp, "slides-jpg")
        check("ODP → JPG 成功",
              job is not None and job.status == "done",
              (job.error if job else "no job") or proc.stderr[-300:])
        if job is not None and job.status == "done":
            jpgs = page_images(job.output, "jpg")
            check("ODP 页图数量为 2", len(jpgs) == 2,
                  str([p.name for p in jpgs]))
    else:
        check("LibreOffice 能生成 ODP 样本", False, proc.stderr[-500:])
else:
    print("  [跳过] 本机没有 LibreOffice")

print("=== 4. 真实 PDF 渲染分支 ===")
pdf = TMP / f"{PREFIX}两页.pdf"
doc = fitz.open()
for i in range(2):
    page = doc.new_page(width=200, height=100)
    page.insert_text((20, 50), f"page {i + 1}")
doc.save(str(pdf))
doc.close()

engine = DocumentEngine()
out_dir = TMP / "pdf_pages"
job = type("J", (), {"progress": 0.0})()
result = engine._render_pdf_images(job, pdf, out_dir, "png", 0.8)
check("PDF 渲染分支成功", result.ok, result.error or "")
check("PDF 渲染出两页",
      len(sorted(out_dir.glob("*-p*.png"))) == 2,
      str(sorted(p.name for p in out_dir.glob("*"))))

for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    elif p.is_file():
        p.unlink()
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
