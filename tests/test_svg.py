"""SVG → PNG / PDF 验收（依赖 LibreOffice Draw）。"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, IMAGE, Format  # noqa: E402
from infrastructure.engines.manager import find_soffice  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_svg"

PREFIX = "svg_test"

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True)
for p in OUT.glob(f"{PREFIX}*"):
    p.unlink(missing_ok=True)

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  PASS  {name}")
    else:
        failed += 1
        print(f"  FAIL  {name}  {detail}")


def main() -> int:
    svg = TMP / f"{PREFIX}_图标.svg"
    svg.write_text(
        "<svg xmlns='http://www.w3.org/2000/svg' width='200' height='100'>"
        "<rect width='200' height='100' fill='#3366cc'/>"
        "<text x='20' y='60' font-size='24' fill='white'>万象</text></svg>",
        encoding="utf-8",
    )
    svc = build_service()
    f = svc.detector.detect(svg)
    check("SVG 识别为图片", f.ext == "svg" and f.category == IMAGE, str(f))
    targets = {t.ext for t in svc.targets_for(svg)}
    check("直接目标含 PNG/PDF", {"png", "pdf"} <= targets, str(targets))

    if not find_soffice():
        print("  SKIP  未找到 LibreOffice")
        shutil.rmtree(TMP, ignore_errors=True)
        print(f"\n=== 结果：{passed} 通过 / {failed} 失败（跳过渲染）===")
        return 0

    for ext, category in (("png", IMAGE), ("pdf", DOCUMENT)):
        jid = svc.convert([svg], Format(ext, category))
        svc.wait_all()
        job = svc.status(jid)
        check(f"SVG → {ext.upper()} 成功",
              job is not None and job.status == "done" and job.output is not None,
              f"{job.status if job else '?'} {job.error if job else ''}")
        if job and job.status == "done" and job.output:
            data = job.output.read_bytes()
            if ext == "png":
                check("PNG 文件头", data[:8] == b"\x89PNG\r\n\x1a\n")
                from PIL import Image
                with Image.open(job.output) as im:
                    check("PNG 尺寸保持 200×100", im.size == (200, 100), str(im.size))
            else:
                check("PDF 文件头", data[:5] == b"%PDF-")

    shutil.rmtree(TMP, ignore_errors=True)
    for p in OUT.glob(f"{PREFIX}*"):
        p.unlink(missing_ok=True)
    print(f"\n=== 结果：{passed} 通过 / {failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
