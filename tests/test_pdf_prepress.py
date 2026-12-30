"""批次 58：按印张拆分 / 加出血（写 TrimBox）/ 折页标记 的引擎级测试。"""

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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_prepress"

PREFIX = "pdfprep_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)
for leftover in list(OUT.glob(f"{PREFIX}*")) + list(TMP.glob(f"{PREFIX}*")):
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


def make_pdf(path: Path, pages: int, size=(500, 700),
             text="Batch 58 body") -> Path:
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((50, 80), f"{text} {index + 1}", fontsize=14)
    doc.set_toc([[1, "第一章", 1], [1, "第二章", min(3, pages)]])
    doc.save(str(path))
    doc.close()
    return path


svc = build_service()


class Out:
    """把服务返回的任务结果摊平成测试里用的 ok / error / output 三件套。"""

    def __init__(self, job):
        self._job = job
        self.ok = bool(job) and job.status == "done"
        self.error = (job.error if job else "") or ""
        self.output = job.output if job else None


def run(src: Path, target: str, preset: dict | None = None,
        language: str = "zh-CN"):
    """走真实服务流程，返回 (结果对象, 产物路径)。"""
    job_id = svc.convert([src], Format(target, "document"),
                         preset=preset or {}, language=language)
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


SRC9 = make_pdf(TMP / f"{PREFIX}_九页.pdf", 9)
SRC4 = make_pdf(TMP / f"{PREFIX}_四页.pdf", 4)

print("=== 1. pdf-signature ===")
result, out = run(SRC4, "pdf-signature", {"signature_size": "4"})
check("按印张拆分完成", result.ok, result.error)
check("产物名带 -折手", out.name == f"{PREFIX}_四页-折手", out.name)
check("产物是文件夹", out.is_dir(), str(out))
parts = sorted(p.name for p in out.glob("*.pdf")) if out else []
check("一帖一个 PDF 且带页码范围", parts == ["01-p0001-0004.pdf"], str(parts))

result, out = run(SRC9, "pdf-signature", {"signature_size": "4"})
check("九页分三帖", result.ok, result.error)
parts = sorted(p.name for p in out.glob("*.pdf")) if out else []
check("帖序与页码范围正确",
      parts == ["01-p0001-0004.pdf", "02-p0005-0008.pdf",
                "03-p0009-0009.pdf"], str(parts))
first = pymupdf.open(str(out / parts[0])) if parts else pymupdf.open()
check("第一帖正好 4 页", first.page_count == 4, str(first.page_count))
last = pymupdf.open(str(out / parts[-1])) if parts else pymupdf.open()
check("末帖只有 1 页", last.page_count == 1, str(last.page_count))
first.close()
last.close()

result, out = run(SRC9, "pdf-signature",
                  {"signature_size": "4", "signature_pad": "blank"})
parts = sorted(p.name for p in out.glob("*.pdf")) if out else []
check("补齐时末帖页数写进文件名",
      parts[-1:] == ["03-p0009-0012.pdf"], str(parts))
padded = pymupdf.open(str(out / parts[-1])) if parts else pymupdf.open()
check("补齐后末帖 4 页", padded.page_count == 4, str(padded.page_count))
blank_text = padded[-1].get_text().strip()
check("补的是空白页", blank_text == "", repr(blank_text[:20]))
padded.close()

result, out = run(SRC9, "pdf-signature", {"signature_size": "6"})
check("非 4 的倍数被拒绝",
      not result.ok and "4 的倍数" in result.error, result.error)
result, out = run(SRC9, "pdf-signature", {"signature_size": "2"})
check("页数过小被拒绝", not result.ok and "4-64" in result.error,
      result.error)
result, out = run(SRC9, "pdf-signature", {"signature_pad": "half"})
check("补齐方式非法被拒绝",
      not result.ok and "none / blank" in result.error, result.error)
result, out = run(SRC4, "pdf-signature", {"signature_size": "4"},
                  language="en")
check("英文产物目录名 -signatures",
      out.name == f"{PREFIX}_四页-signatures", out.name)

print("\n=== 2. pdf-bleed-add ===")
result, out = run(SRC4, "pdf-bleed-add", {"bleed_size": "3"})
check("加出血完成", result.ok, result.error)
check("产物名带 -出血", out.name == f"{PREFIX}_四页-出血.pdf", out.name)
bb = pymupdf.open(str(out)) if out else pymupdf.open()
offsets = 3 / 25.4 * 72
check("纸面四边各外扩一次",
      abs(bb[0].rect.width - (500 + 2 * offsets)) < 0.3
      and abs(bb[0].rect.height - (700 + 2 * offsets)) < 0.3, str(bb[0].rect))
trim = bb.xref_get_key(bb[0].xref, "TrimBox")
check("TrimBox 记成原纸面", trim[0] == "array"
      and trim[1].replace("[", "").split()[2] == "500", str(trim))
bleed_key = bb.xref_get_key(bb[0].xref, "BleedBox")
check("BleedBox 与撑开后一致", bleed_key[0] == "array"
      and abs(float(bleed_key[1].strip("[] ").split()[2])
              - (500 + offsets)) < 0.3, str(bleed_key))
check("文字仍然可提取", "Batch 58 body" in bb[0].get_text(),
      repr(bb[0].get_text()[:30]))
check("书签保留", len(bb.get_toc()) == 2, str(len(bb.get_toc())))
bb.close()

result, out = run(SRC4, "pdf-bleed-add", {"bleed_size": "0"})
check("零出血被拒绝", not result.ok and "0.1-20" in result.error, result.error)
result, out = run(SRC4, "pdf-bleed-add", {"bleed_size": "25"})
check("过大出血被拒绝", not result.ok and "0.1-20" in result.error,
      result.error)
result, out = run(SRC4, "pdf-bleed-add", {"bleed_size": "abc"})
check("非数字出血被拒绝", not result.ok and "必须是数字" in result.error,
      result.error)
result, out = run(SRC4, "pdf-bleed-add", {"bleed_size": "5"}, language="en")
check("英文产物名 -bleed", out.name == f"{PREFIX}_四页-bleed.pdf", out.name)

print("\n=== 3. pdf-fold-marks ===")
result, out = run(SRC4, "pdf-fold-marks", {"fold_cols": "2", "fold_rows": "1"})
check("折页标记完成", result.ok, result.error)
check("产物名带 -折页标记",
      out.name == f"{PREFIX}_四页-折页标记.pdf", out.name)
fm = pymupdf.open(str(out)) if out else pymupdf.open()
lines = fm[0].get_drawings()
check("2 纵 1 横共 6 条短线", len(lines) == 6, str(len(lines)))
xs = sorted({round(item["rect"].x0, 1) for item in lines
             if item["rect"].width < 1})
check("纵向短线落在 1/3 与 2/3 处",
      len(xs) == 2 and abs(xs[0] - 500 / 3) < 1.5
      and abs(xs[1] - 500 * 2 / 3) < 1.5, str(xs))
tick = 5 / 25.4 * 72
heights = [item["rect"].height for item in lines if item["rect"].width < 1]
check("短线长度约 5 毫米",
      heights and all(abs(h - tick) < 1.2 for h in heights),
      str([round(h, 1) for h in heights]))
check("页面尺寸没变",
      abs(fm[0].rect.width - 500) < 0.3, str(fm[0].rect))
check("正文没被动过", "Batch 58 body" in fm[0].get_text(),
      repr(fm[0].get_text()[:20]))
fm.close()

result, out = run(SRC4, "pdf-fold-marks",
                  {"fold_cols": "2", "fold_rows": "1", "fold_style": "lines"})
check("整页虚线完成", result.ok, result.error)
fl = pymupdf.open(str(out)) if out else pymupdf.open()
full = [item for item in fl[0].get_drawings() if item["rect"].height > 100]
check("两条竖虚线贯通整页", len(full) == 2, str(len(full)))
check("竖虚线高度等于页高",
      all(abs(item["rect"].height - 700) < 1 for item in full),
      str([round(item["rect"].height, 1) for item in full]))
fl.close()

result, out = run(SRC4, "pdf-fold-marks", {"fold_cols": "0", "fold_rows": "0"})
check("折数全 0 被拒绝",
      not result.ok and "没有折页线" in result.error, result.error)
result, out = run(SRC4, "pdf-fold-marks", {"fold_cols": "9"})
check("折数越界被拒绝", not result.ok and "0-8" in result.error, result.error)
result, out = run(SRC4, "pdf-fold-marks", {"fold_length": "1"})
check("标记过短被拒绝", not result.ok and "2-20" in result.error,
      result.error)
result, out = run(SRC4, "pdf-fold-marks", {"fold_style": "dash"})
check("样式非法被拒绝",
      not result.ok and "ticks / lines" in result.error, result.error)
result, out = run(SRC4, "pdf-fold-marks", {"fold_cols": "1", "fold_rows": "0"},
                  language="en")
check("英文产物名 -fold-marks",
      out.name == f"{PREFIX}_四页-fold-marks.pdf", out.name)

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
