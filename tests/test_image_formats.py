"""图片扩展格式测试：TGA / PPM / PGM / PCX / JPEG 2000 / DDS，以及 PSD 只读探测。"""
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

TMP = ROOT / ".runtime" / "temp" / "image_formats_test"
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


def convert(svc, src: Path, ext: str):
    jid = svc.convert([src], Format(ext, IMAGE))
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
    Image.new("RGBA", (64, 48), (220, 30, 30, 128)).save(base)

    print("\n=== 1. 目标列表 ===")
    targets = {t.ext for t in svc.targets_for(base) if t.category == IMAGE}
    check("新增 TGA/PPM/PGM/PCX/JP2/DDS 目标",
          {"tga", "ppm", "pgm", "pcx", "jp2", "dds"} <= targets, str(targets))
    check("PSD 不作为输出", "psd" not in targets, str(targets))
    check("保留原有 PNG/JPG/WebP", {"png", "jpg", "webp"} <= targets, str(targets))

    print("\n=== 2. 生成新格式 ===")
    outputs: dict[str, Path] = {}
    for ext in ("tga", "ppm", "pgm", "pcx", "jp2", "dds"):
        status, out, err = convert(svc, base, ext)
        check(f"png → {ext} 完成", status == "done" and bool(out), f"{status} {err}")
        if out:
            outputs[ext] = out
            with Image.open(out) as im:
                check(f"{ext} 尺寸保持", im.size == (64, 48), str(im.size))
                check(f"{ext} 可被 Pillow 读回", im.format is not None, str(im.format))

    print("\n=== 3. 新格式作为源 ===")
    for ext, src in outputs.items():
        status, out, err = convert(svc, src, "png")
        check(f"{ext} → png 完成", status == "done" and bool(out), f"{status} {err}")
        if out:
            with Image.open(out) as im:
                check(f"{ext} 回 PNG 尺寸", im.size == (64, 48), str(im.size))

    print("\n=== 4. 魔数探测（不信任扩展名） ===")
    # PPM：改名为 .bin 仍应按 P6 魔数识别
    ppm_bytes = outputs["ppm"].read_bytes()
    ppm_bin = TMP / "actually_ppm.bin"
    ppm_bin.write_bytes(ppm_bytes)
    check("PPM 魔数识别", svc.detector.detect(ppm_bin).ext == "ppm",
          str(svc.detector.detect(ppm_bin)))

    pcx_bin = TMP / "actually_pcx.bin"
    pcx_bin.write_bytes(outputs["pcx"].read_bytes())
    check("PCX 魔数识别", svc.detector.detect(pcx_bin).ext == "pcx",
          str(svc.detector.detect(pcx_bin)))

    jp2_bin = TMP / "actually_jp2.bin"
    jp2_bin.write_bytes(outputs["jp2"].read_bytes())
    check("JPEG 2000 魔数识别", svc.detector.detect(jp2_bin).ext == "jp2",
          str(svc.detector.detect(jp2_bin)))

    dds_bin = TMP / "actually_dds.bin"
    dds_bin.write_bytes(outputs["dds"].read_bytes())
    check("DDS 魔数识别", svc.detector.detect(dds_bin).ext == "dds",
          str(svc.detector.detect(dds_bin)))

    # PSD 只做格式头探测：Pillow 没有 PSD 写出器，这里只验证识别与目标列表
    psd = TMP / "fake.psd"
    psd.write_bytes(b"8BPS" + b"\x00" * 64)
    check("PSD 魔数识别", svc.detector.detect(psd).ext == "psd",
          str(svc.detector.detect(psd)))
    psd_targets = {t.ext for t in svc.targets_for(psd) if t.category == IMAGE}
    check("PSD 可作为图片源", "png" in psd_targets, str(psd_targets))

    print("\n=== 5. 非法输入不崩溃 ===")
    bad = TMP / "bad.pcx"
    bad.write_bytes(b"\x0a\x00\x01\x08" + b"\x00" * 20)
    status, out, err = convert(svc, bad, "png")
    check("坏 PCX 失败且原因可读", status == "failed" and bool(err),
          f"{status} {err}")

    print(f"\n=== 结果：{passed} 通过，{failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
