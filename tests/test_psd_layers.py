"""PSD 分层导出验收：每层 PNG、清单、预览图与错误清理。

生成一个 12×12、两层（全幅背景 + 6×6 前景）的 RGB(A) PSD，
不依赖外部样例文件；覆盖目标列表、图层尺寸/颜色、透明度、
可见性、layers.json、preview.png 和损坏 PSD 的失败清理。
"""
from __future__ import annotations

import json
import shutil
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import IMAGE, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_psd_layers"

PREFIX = "psd_layers_test"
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


def be16(v: int) -> bytes:
    return struct.pack(">H", v)


def be32(v: int) -> bytes:
    return struct.pack(">I", v)


def s16(v: int) -> bytes:
    return struct.pack(">h", v)


def s32(v: int) -> bytes:
    return struct.pack(">i", v)


def pascal(name: str) -> bytes:
    raw = name.encode("ascii")
    data = bytes([len(raw)]) + raw
    while len(data) % 4:
        data += b"\0"
    return data


def layer_record(name: str, top: int, left: int, bottom: int, right: int,
                 channels: list[tuple[int, bytes]], opacity: int = 255) -> bytes:
    width, height = right - left, bottom - top
    rec = s32(top) + s32(left) + s32(bottom) + s32(right)
    rec += be16(len(channels))
    for cid, _data in channels:
        rec += s16(cid) + be32(2 + width * height)
    rec += b"8BIM" + b"norm" + bytes([opacity, 0, 0, 0])
    extra = be32(0) + be32(0) + pascal(name)
    rec += be32(len(extra)) + extra
    return rec


def plane(w: int, h: int, value: int) -> bytes:
    return bytes([value]) * (w * h)


def make_psd(path: Path) -> None:
    w = h = 12
    bg_channels = [
        (0, plane(w, h, 220)), (1, plane(w, h, 40)),
        (2, plane(w, h, 40)), (-1, plane(w, h, 255)),
    ]
    fg_w = fg_h = 6
    fg_channels = [
        (0, plane(fg_w, fg_h, 40)), (1, plane(fg_w, fg_h, 200)),
        (2, plane(fg_w, fg_h, 80)), (-1, plane(fg_w, fg_h, 255)),
    ]
    records = layer_record("Background", 0, 0, h, w, bg_channels)
    records += layer_record("Green Box", 2, 2, 8, 8, fg_channels, opacity=180)
    channel_data = b""
    for channels in (bg_channels, fg_channels):
        for _cid, data in channels:
            channel_data += be16(0) + data

    layer_info_body = s16(2) + records + channel_data
    layer_info = be32(len(layer_info_body)) + layer_info_body
    layer_and_mask = be32(len(layer_info) + 4) + layer_info + be32(0)

    red = bytearray([220] * (w * h))
    green = bytearray([40] * (w * h))
    blue = bytearray([40] * (w * h))
    alpha = bytearray([255] * (w * h))
    for y in range(2, 8):
        for x in range(2, 8):
            i = y * w + x
            red[i], green[i], blue[i] = 40, 200, 80

    header = (b"8BPS" + be16(1) + b"\0" * 6 + be16(4)
              + be32(h) + be32(w) + be16(8) + be16(3))
    body = (be32(0) + be32(0) + layer_and_mask + be16(0)
            + bytes(red) + bytes(green) + bytes(blue) + bytes(alpha))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + body)


def run_convert(path: Path, target: str):
    jid = svc.convert([path], Format(target, IMAGE), preset={})
    svc.wait_all()
    return svc.status(jid)


svc = build_service()
psd = TMP / f"{PREFIX}.psd"
make_psd(psd)

print("\n=== 1. 目标列表 ===")
targets = [t.ext for t in svc.targets_for(psd)]
check("PSD 可分层导出", "psd-layers" in targets, str(targets))
check("PSD 仍可转 PNG", "png" in targets, str(targets))
png = TMP / f"{PREFIX}_plain.png"
Image.new("RGB", (4, 4), "white").save(png)
check("普通图片不出现分层目标",
      "psd-layers" not in [t.ext for t in svc.targets_for(png)],
      str([t.ext for t in svc.targets_for(png)]))

print("\n=== 2. PSD 分层导出 ===")
job = run_convert(psd, "psd-layers")
check("分层任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out_dir = job.output if job else None
check("输出为 -图层 目录",
      out_dir is not None and out_dir.is_dir() and out_dir.name.endswith("-图层"),
      str(out_dir))
manifest_path = out_dir / "layers.json" if out_dir else None
check("生成 layers.json", bool(manifest_path and manifest_path.is_file()),
      str(manifest_path))

manifest = {}
if manifest_path and manifest_path.is_file():
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
check("清单记录画布与层数",
      manifest.get("width") == 12 and manifest.get("height") == 12
      and manifest.get("layer_count") == 2, str(manifest)[:300])
names = [layer.get("name") for layer in manifest.get("layers", [])]
check("图层顺序与名称保留", names == ["Background", "Green Box"], str(names))
foreground = (manifest.get("layers") or [{}, {}])[-1]
check("透明度与可见性保留",
      foreground.get("opacity") == 0.706 and foreground.get("visible") is True,
      str(foreground))
check("前景 bbox 保留",
      foreground.get("bbox") == [2, 2, 8, 8], str(foreground.get("bbox")))

files = [layer.get("file") for layer in manifest.get("layers", [])]
check("两层各有一张 PNG",
      files[0] == "01_Background.png" and files[1] == "02_Green Box.png",
      str(files))
bg_file = out_dir / files[0] if out_dir and files[0] else None
fg_file = out_dir / files[1] if out_dir and files[1] else None
check("背景 PNG 尺寸 12×12",
      bool(bg_file and bg_file.is_file())
      and Image.open(bg_file).size == (12, 12), str(bg_file))
check("前景 PNG 尺寸 6×6",
      bool(fg_file and fg_file.is_file())
      and Image.open(fg_file).size == (6, 6), str(fg_file))
if bg_file and bg_file.is_file():
    with Image.open(bg_file) as img:
        check("背景像素为红色",
              img.convert("RGBA").getpixel((0, 0)) == (220, 40, 40, 255),
              str(img.convert("RGBA").getpixel((0, 0))))
if fg_file and fg_file.is_file():
    with Image.open(fg_file) as img:
        check("前景像素为绿色",
              img.convert("RGBA").getpixel((0, 0)) == (40, 200, 80, 255),
              str(img.convert("RGBA").getpixel((0, 0))))

preview = out_dir / "preview.png" if out_dir else None
check("生成合并预览 preview.png", bool(preview and preview.is_file()),
      str(preview))
if preview and preview.is_file():
    with Image.open(preview) as img:
        check("预览尺寸与画布一致", img.size == (12, 12), str(img.size))

print("\n=== 3. 损坏 PSD 的错误与清理 ===")
bad = TMP / f"{PREFIX}_bad.psd"
bad.write_bytes(b"8BPS" + b"\0" * 80)
job = run_convert(bad, "psd-layers")
check("损坏 PSD 失败并给出原因",
      job is not None and job.status == "failed"
      and "PSD" in (job.error or ""), str(job.error if job else ""))
check("失败不残留图层目录",
      not any(OUT.glob(f"{bad.stem}-图层*")), str(list(OUT.glob(f"{bad.stem}-图层*"))))

print(f"\n结果：{passed} 通过，{failed} 失败")
for p in OUT.glob(f"{PREFIX}*"):
    try:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    except OSError:
        pass
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)
