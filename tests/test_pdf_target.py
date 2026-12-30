"""批次 64 验收：pdf-shrink 按目标体积压缩。

覆盖：
- 源文件本来就在目标以内 → 原样复制（字节一致，不做无意义的再压）；
- 多档 DPI × 质量逐级逼近：300 KB / 150 KB 两档达标，页数不变、可再次打开；
- 目标过小时如实失败，报「最小只能到 N KB」并指出达成档位；
- 纯文本/矢量 PDF 无图可降采样 → 明确原因，不谎报成功；
- 参数校验：非整数、越界（<10 / >512000）；
- 与显式 --shrink-dpi 同时给时以目标体积为准；
- 失败不留半成品（无 .trying.pdf、无正式产物）；
- 集中校验：非图片、非 pdf-shrink 的目标携带 target_kb 会被拦下。
"""
from __future__ import annotations

import io
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fitz  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_target"

PREFIX = "pdftarget_test"

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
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
PDF_SHRINK = Format("pdf-shrink", DOCUMENT)


def run_convert(sources, target, preset=None):
    jid = svc.convert(sources, target, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def make_noisy_pdf(path: Path, pages: int = 3) -> None:
    """每页整幅噪点 JPEG：分辨率高于目标 DPI，才有降采样空间。"""
    img = Image.effect_noise((1200, 1600), 48).convert("RGB")
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=92)
    raw = buf.getvalue()
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_image(fitz.Rect(0, 0, 595, 842), stream=raw)
    doc.save(str(path))
    doc.close()


def make_text_pdf(path: Path) -> None:
    """纯矢量文本 PDF，且体积大于最低目标档（10 KB），才走得到「无图可降」分支。"""
    doc = fitz.open()
    for i in range(8):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 40), f"Vector text page {i + 1} only.", fontsize=14)
        for line in range(1, 55):
            page.insert_text(
                (60, 40 + line * 14),
                f"{i + 1}-{line:02d} This page carries plain text and vector "
                "rules, no embedded raster image at all.",
                fontsize=8,
            )
    doc.save(str(path))
    doc.close()


def page_count(path: Path) -> int:
    doc = fitz.open(str(path))
    try:
        return doc.page_count
    finally:
        doc.close()


noisy = TMP / f"{PREFIX}_噪点.pdf"
make_noisy_pdf(noisy)
text_pdf = TMP / f"{PREFIX}_纯文本.pdf"
make_text_pdf(text_pdf)
print(f"\n源文件：噪点 {noisy.stat().st_size / 1024:.0f} KB")
assert noisy.stat().st_size > 900 * 1024, "噪点样本太小，压不动就测不出体积"

print("\n=== 1. 本来就在目标以内 → 原样复制 ===")
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 5000})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    check("体积与原文件一致（未重压）",
          job.output.stat().st_size == noisy.stat().st_size,
          f"{job.output.stat().st_size} vs {noisy.stat().st_size}")
    check("页数不变", page_count(job.output) == 3)
    job.output.unlink(missing_ok=True)

print("\n=== 2. 目标 300 KB 达标 ===")
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 300})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
best300 = None
if ok:
    size = job.output.stat().st_size
    best300 = size
    check("≤ 300 KB", size <= 300 * 1024, f"{size / 1024:.0f} KB")
    check("页数不变", page_count(job.output) == 3)
    check("进度到 1.0", job.progress >= 1.0, str(job.progress))
    check("无 .trying 临时文件",
          not list(TMP.glob("*.trying.pdf")) and
          not list(OUT.glob("*.trying.pdf")))
    job.output.unlink(missing_ok=True)

print("\n=== 3. 目标 150 KB 更狠一档 ===")
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 150})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    size = job.output.stat().st_size
    check("≤ 150 KB", size <= 150 * 1024, f"{size / 1024:.0f} KB")
    if best300:
        check("比 300 KB 档更小", size < best300, f"{size} < {best300}")
    check("页数不变", page_count(job.output) == 3)
    job.output.unlink(missing_ok=True)

print("\n=== 4. 目标过小 → 如实失败 ===")
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 40})
check("失败", job.status != "done", job.status)
err = job.error or ""
check("说明做不到", "压到 40 KB 做不到" in err, err)
check("给出可达最小体积", "最小只能到" in err, err)
check("给出达成档位", "DPI / 质量" in err, err)
check("建议调大目标或拆卷", "调大" in err, err)
check("不产生产物", not (job.output and job.output.exists()) if job.output else True)
check("无 .trying 残留", not list(TMP.glob("*.trying.pdf")))

print("\n=== 5. 纯文本 PDF 没有可降采样图片 ===")
print(f"  纯文本样本 {text_pdf.stat().st_size / 1024:.0f} KB")
assert text_pdf.stat().st_size > 12 * 1024, "纯文本样本太小，会走「本来就在目标以内」分支"
job = run_convert([text_pdf], PDF_SHRINK, {"target_kb": 10})
check("失败", job.status != "done", job.status)
err = job.error or ""
check("说明无从下手", "没有可降采样" in err or "没有图片" in err, err)
check("提供替代建议", "PDF 压缩" in err, err)

print("\n=== 6. 参数校验 ===")
job = run_convert([noisy], PDF_SHRINK, {"target_kb": "abc"})
check("非整数被拒", job.status != "done" and "整数" in (job.error or ""),
      job.error)
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 5})
check("过小被拒", job.status != "done" and "10-512000" in (job.error or ""),
      job.error)
job = run_convert([noisy], PDF_SHRINK, {"target_kb": 600000})
check("过大被拒", job.status != "done" and "10-512000" in (job.error or ""),
      job.error)

print("\n=== 7. 与显式 DPI 同时给：以目标体积为准 ===")
job = run_convert([noisy], PDF_SHRINK,
                  {"target_kb": 300, "shrink_dpi": 300, "shrink_quality": 90})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    check("按目标体积而非 300 DPI 出结果",
          job.output.stat().st_size <= 300 * 1024,
          f"{job.output.stat().st_size / 1024:.0f} KB")
    job.output.unlink(missing_ok=True)

print("\n=== 8. 集中校验：非图片、非 pdf-shrink 目标不许带 target_kb ===")
txt = TMP / f"{PREFIX}_说明.txt"
txt.write_text("hello", encoding="utf-8")
job = run_convert([txt], Format("pdf", DOCUMENT), {"target_kb": 100})
check("被拦下", job.status != "done", job.status)
check("错误码正确", job.error_code == "job.target_size_unsupported"
      if hasattr(job, "error_code") else "job.target_size_unsupported" in str(job),
      str(getattr(job, "error_code", "")))
check("提示指向 PDF 瘦身", "PDF 瘦身" in (job.error or ""), job.error)

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
