"""Radiance HDR / OpenEXR 高动态范围图片测试。

HDR 复用 OpenCV（pdf2docx 的传递依赖），EXR 用轻量 OpenEXR wheel；
两者都是主包依赖，因此本套件不 SKIP，直接验证双向读写、透明通道、
长边缩放、同格式复制、坏文件、PDF 与魔数探测。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from bootstrap import build_service  # noqa: E402
from domain.model import IMAGE, Format  # noqa: E402
from infrastructure.engines import hdr as hdr_engine  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "hdr_test"
passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}  {detail}")


def convert(svc, src: Path, ext: str, preset: dict | None = None):
    jid = svc.convert([src], Format(ext, IMAGE), preset=preset)
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


def main() -> int:
    from PIL import Image

    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    svc = build_service()
    svc.storage.set_default_dir(TMP / "out")

    base = TMP / "base.png"
    Image.new("RGB", (72, 48), (30, 120, 220)).save(base)
    alpha = TMP / "alpha.png"
    Image.new("RGBA", (48, 32), (220, 30, 60, 128)).save(alpha)

    print("\n=== 1. 读写器与目标列表 ===")
    check("OpenEXR 读写器就位", hdr_engine.available("exr") is True)
    check("OpenCV HDR 读写器就位", hdr_engine.available("hdr") is True)
    targets = {t.ext for t in svc.targets_for(base) if t.category == IMAGE}
    check("PNG 目标包含 EXR / HDR", {"exr", "hdr"} <= targets, str(targets))

    original = hdr_engine.available
    hdr_engine.available = lambda ext=None: False
    try:
        hidden = {t.ext for t in svc.targets_for(base) if t.category == IMAGE}
        check("读写器缺失时隐藏 EXR / HDR",
              "exr" not in hidden and "hdr" not in hidden, str(hidden))
    finally:
        hdr_engine.available = original

    print("\n=== 2. PNG → EXR ===")
    status, out, err = convert(svc, base, "exr")
    exr = Path(out) if out else None
    check("png → exr 完成", status == "done" and bool(exr), f"{status} {err}")
    if exr:
        check("EXR 魔数正确", exr.read_bytes()[:4] == b"v/1\x01",
              exr.read_bytes()[:4].hex())
        check("EXR 文件非空", exr.stat().st_size > 100, str(exr.stat().st_size))
        check("EXR 可被探测器识别",
              svc.detector.detect(exr).ext == "exr", str(svc.detector.detect(exr)))

    print("\n=== 3. EXR 作为源 ===")
    if exr:
        for ext in ("png", "jpg", "webp"):
            status, out, err = convert(svc, exr, ext)
            check(f"exr → {ext} 完成", status == "done" and bool(out),
                  f"{status} {err}")
            if out:
                with Image.open(out) as im:
                    check(f"exr → {ext} 尺寸保持", im.size == (72, 48), str(im.size))
        status, out, err = convert(svc, exr, "png")
        if out:
            with Image.open(out) as im:
                check("exr → png 颜色接近原图",
                      all(abs(a - b) <= 3 for a, b in zip(im.getpixel((8, 8)),
                                                          (30, 120, 220), strict=True)),
                      str(im.getpixel((8, 8))))

    print("\n=== 4. PNG → HDR ===")
    status, out, err = convert(svc, base, "hdr")
    hdr_file = Path(out) if out else None
    check("png → hdr 完成", status == "done" and bool(hdr_file), f"{status} {err}")
    if hdr_file:
        check("HDR 文件头正确",
              hdr_file.read_bytes().startswith(b"#?RADIANCE"),
              hdr_file.read_bytes()[:16].hex())
        check("HDR 文件非空", hdr_file.stat().st_size > 50, str(hdr_file.stat().st_size))
        check("HDR 可被探测器识别",
              svc.detector.detect(hdr_file).ext == "hdr",
              str(svc.detector.detect(hdr_file)))

    print("\n=== 5. HDR 作为源 ===")
    if hdr_file:
        status, out, err = convert(svc, hdr_file, "png")
        check("hdr → png 完成", status == "done" and bool(out), f"{status} {err}")
        if out:
            with Image.open(out) as im:
                check("hdr → png 尺寸保持", im.size == (72, 48), str(im.size))
                check("hdr → png 未变全黑", sum(im.getpixel((8, 8))) > 60,
                      str(im.getpixel((8, 8))))

    print("\n=== 6. 透明通道 ===")
    status, out, err = convert(svc, alpha, "exr")
    if status == "done" and out:
        check("RGBA → EXR 保留透明通道",
              hdr_engine.load_image(out).mode == "RGBA", "")
        status, back, err = convert(svc, Path(out), "png")
        if status == "done" and back:
            with Image.open(back) as im:
                check("EXR 透明通道回读为 RGBA", im.mode == "RGBA", im.mode)
                check("EXR 透明度接近 128",
                      abs(im.getpixel((4, 4))[3] - 128) <= 3,
                      str(im.getpixel((4, 4))))
    status, out, err = convert(svc, alpha, "hdr")
    if status == "done" and out:
        check("HDR 无透明通道，输出为 RGB",
              hdr_engine.load_image(out).mode == "RGB", "")
        check("HDR 透明区域按黑底合成",
              max(hdr_engine.load_image(out).getpixel((4, 4))) < 230,
              str(hdr_engine.load_image(out).getpixel((4, 4))))

    print("\n=== 7. 长边缩放与同格式复制 ===")
    status, out, err = convert(svc, exr, "exr", {"max_edge": 32})
    check("EXR 支持长边缩放", status == "done" and bool(out), f"{status} {err}")
    if out:
        with hdr_engine.load_image(out) as im:
            check("缩放后 EXR 长边为 32", max(im.size) == 32, str(im.size))

    status, copied, err = convert(svc, exr, "exr")
    check("EXR → EXR 完成", status == "done" and bool(copied), f"{status} {err}")
    if copied:
        check("同格式 EXR 直接复制，不压成 8 位",
              Path(copied).read_bytes() == exr.read_bytes(), "")

    print("\n=== 8. PDF 与多图合成 ===")
    status, out, err = convert(svc, hdr_file, "pdf")
    check("HDR → PDF 完成", status == "done" and bool(out), f"{status} {err}")
    if out:
        check("PDF 文件头正确", Path(out).read_bytes().startswith(b"%PDF"), "")
    jid = svc.convert([hdr_file, base], Format("pdf", IMAGE))
    svc.wait_all()
    job = svc.status(jid)
    check("HDR + PNG 合成多页 PDF",
          job is not None and job.status == "done" and bool(job.output),
          f"{getattr(job, 'status', '?')} {getattr(job, 'error', '')}")
    if job and job.output:
        from pypdf import PdfReader

        check("合成 PDF 为 2 页", len(PdfReader(str(job.output)).pages) == 2, "")

    print("\n=== 9. 坏文件与魔数 ===")
    bad_exr = TMP / "bad.exr"
    bad_exr.write_bytes(exr.read_bytes()[:32] if exr else b"v/1\x01")
    status, _, err = convert(svc, bad_exr, "png")
    check("坏 EXR 失败且原因可读", status == "failed" and "EXR" in (err or ""),
          f"{status} {err}")

    bad_hdr = TMP / "bad.hdr"
    bad_hdr.write_bytes(b"#?RADIANCE\nFORMAT=32-bit_rle_rgbe\n\n-Y 8 +X 8\n" + b"\x00" * 4)
    status, _, err = convert(svc, bad_hdr, "png")
    check("坏 HDR 失败且原因可读", status == "failed" and "HDR" in (err or ""),
          f"{status} {err}")

    fake_exr = TMP / "fake.bin"
    fake_exr.write_bytes(b"v/1\x01" + b"\x00" * 32)
    check("EXR 魔数识别", svc.detector.detect(fake_exr).ext == "exr",
          str(svc.detector.detect(fake_exr)))
    fake_hdr = TMP / "fake2.bin"
    fake_hdr.write_bytes(b"#?RADIANCE\n" + b"\x00" * 16)
    check("HDR 魔数识别", svc.detector.detect(fake_hdr).ext == "hdr",
          str(svc.detector.detect(fake_hdr)))

    print(f"\n结果：{passed} 通过，{failed} 失败")
    return 0 if failed == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
