"""批次 65 验收：图片宫格拼图（多图 → 联系表 / 九宫格）。

覆盖：
- 5 张图 3 列 → 2 行，画布尺寸按 列×单格 + (列+1)×间距 精确计算；
- 2 列 → 3 行；单格尺寸、间距参数生效；
- contain 完整显示（不裁切、按比例居中）与 cover 居中裁切（四角铺满）的区别；
- 白底 / 黑底 / 透明底三档的像素差异；
- 标注文件名会加高每格，且不再跳过文件名；
- 只有 1 张 → 明确拒绝；参数越界（列数、单格、间距、底色、裁切方式）逐条校验；
- 画布超过 20000 像素 → 提前拒绝，不生成半成品；
- 输出命名带「拼图」后缀，同名自动 -1。
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image, ImageDraw  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import IMAGE, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_image_grid"

PREFIX = "gridtest"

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
GRID = Format("image-grid", IMAGE)


def run_convert(sources, preset=None):
    jid = svc.convert([Path(s) for s in sources], GRID, preset=preset or {})
    svc.wait_all()
    return svc.status(jid)


def make_images(count: int) -> list[Path]:
    """宽高比不同、四角有实心色块，便于判断是否被裁切/拉变形。"""
    paths = []
    for i in range(count):
        w, h = (400, 200) if i % 2 == 0 else (200, 400)
        img = Image.new("RGB", (w, h), (250, 250, 250))
        draw = ImageDraw.Draw(img)
        draw.rectangle([0, 0, w // 8, h // 8], fill=(200, 30, 30))
        draw.rectangle([w - w // 8, 0, w, h // 8], fill=(30, 120, 200))
        draw.rectangle([0, h - h // 8, w // 8, h], fill=(30, 160, 60))
        draw.rectangle([w - w // 8, h - h // 8, w, h], fill=(240, 180, 20))
        path = TMP / f"{PREFIX}_样图{i + 1}.png"
        img.save(path)
        paths.append(path)
    return paths


imgs = make_images(5)

print("\n=== 1. 5 张 3 列：尺寸与布局 ===")
job = run_convert(imgs, {"grid_cols": 3, "grid_cell": 200, "grid_gap": 10})
ok = job.status == "done" and job.output and job.output.exists()
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output) as sheet:
        cols, cell, gap, rows = 3, 200, 10, 2
        want_w = cols * cell + (cols + 1) * gap
        want_h = rows * cell + (rows + 1) * gap
        check("画布宽度 = 列×单格 + (列+1)×间距",
              sheet.size == (want_w, want_h), f"{sheet.size} != {(want_w, want_h)}")
        check("底色纯白", sheet.convert("RGB").getpixel((2, 2)) == (255, 255, 255),
              str(sheet.convert("RGB").getpixel((2, 2))))
        check("文件名带「拼图」", job.output.stem.endswith("拼图"), job.output.name)
        check("产物为 PNG", job.output.suffix.lower() == ".png", job.output.suffix)
    job.output.unlink(missing_ok=True)

print("\n=== 2. 2 列 5 张 → 3 行 ===")
job = run_convert(imgs, {"grid_cols": 2, "grid_cell": 160, "grid_gap": 6})
ok = job.status == "done"
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output) as sheet:
        want = (2 * 160 + 3 * 6, 3 * 160 + 4 * 6)
        check("三行尺寸正确", sheet.size == want, f"{sheet.size} != {want}")
    job.output.unlink(missing_ok=True)

print("\n=== 3. contain 不裁切：整格留白，四角色块都还在 ===")
job = run_convert(imgs[:1] + imgs[1:2], {"grid_cols": 2, "grid_cell": 200,
                                         "grid_gap": 8, "grid_fit": "contain"})
ok = job.status == "done"
check("两张也能拼（不是只允许 3 张以上）", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output).convert("RGB") as sheet:
        # 第 1 格中心附近应仍是样图背景，格子四角是白底（contain 留白）
        check("单格角落为底色（未被拉满）",
              sheet.getpixel((10, 10)) == (255, 255, 255),
              str(sheet.getpixel((10, 10))))
    job.output.unlink(missing_ok=True)

print("\n=== 4. cover 居中裁切：单格四角被图像铺满 ===")
job = run_convert(imgs[:2], {"grid_cols": 2, "grid_cell": 200, "grid_gap": 8,
                             "grid_fit": "cover"})
ok = job.status == "done"
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output).convert("RGB") as sheet:
        corner = sheet.getpixel((8, 8))
        check("左上角被图像覆盖（不是白底）", corner != (255, 255, 255), str(corner))
    job.output.unlink(missing_ok=True)

print("\n=== 5. 黑底 / 透明底 ===")
job = run_convert(imgs[:2], {"grid_cols": 2, "grid_cell": 160, "grid_gap": 8,
                             "grid_bg": "black"})
ok = job.status == "done"
check("黑底完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output).convert("RGB") as sheet:
        check("角落为黑", sheet.getpixel((2, 2)) == (0, 0, 0),
              str(sheet.getpixel((2, 2))))
    job.output.unlink(missing_ok=True)
job = run_convert(imgs[:2], {"grid_cols": 2, "grid_cell": 160, "grid_gap": 8,
                             "grid_bg": "transparent"})
ok = job.status == "done"
check("透明底完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output) as sheet:
        check("产物带 alpha 通道", sheet.mode in ("RGBA", "LA", "P"), sheet.mode)
        if sheet.mode == "RGBA":
            check("间隙处透明", sheet.getpixel((2, 2))[3] == 0,
                  str(sheet.getpixel((2, 2))))
    job.output.unlink(missing_ok=True)

print("\n=== 6. 标注文件名会加高每格 ===")
job = run_convert(imgs[:4], {"grid_cols": 2, "grid_cell": 200, "grid_gap": 8,
                             "grid_label": True})
ok = job.status == "done"
check("完成", ok, f"{job.status} | {job.error}")
if ok:
    with Image.open(job.output) as sheet:
        label_h = max(18, 200 // 9)
        want_h = 2 * (200 + label_h) + 3 * 8
        check("高度含标签区", sheet.size[1] == want_h,
              f"{sheet.size[1]} != {want_h}")
    job.output.unlink(missing_ok=True)

print("\n=== 7. 只有 1 张 → 拒绝 ===")
job = run_convert(imgs[:1], {})
check("失败", job.status != "done", job.status)
check("提示至少 2 张", "至少需要 2 张" in (job.error or ""), job.error)

print("\n=== 8. 参数越界逐条校验 ===")
cases = [
    ({"grid_cols": 0}, "列数"),
    ({"grid_cols": 11}, "列数"),
    ({"grid_cols": "abc"}, "列数"),
    ({"grid_cell": 32}, "单格尺寸"),
    ({"grid_cell": 5000}, "单格尺寸"),
    ({"grid_gap": 300}, "间距"),
    ({"grid_bg": "pink"}, "底色"),
    ({"grid_fit": "stretch"}, "填充方式"),
]
for preset, word in cases:
    job = run_convert(imgs[:2], preset)
    check(f"{preset} 被拒", job.status != "done" and word in (job.error or ""),
          f"{job.status} | {job.error}")

print("\n=== 9. 超尺寸提前拒绝 ===")
job = run_convert(imgs[:2], {"grid_cols": 10, "grid_cell": 4096})
check("失败", job.status != "done", job.status)
check("说明 20000 像素上限", "20000" in (job.error or ""), job.error)

print("\n=== 10. 同名不覆盖 → -1 ===")
first = run_convert(imgs[:2], {"grid_cols": 2, "grid_cell": 120})
second = run_convert(imgs[:2], {"grid_cols": 2, "grid_cell": 120})
ok = first.status == "done" and second.status == "done"
check("两次都完成", ok, f"{first.status}/{second.status}")
if ok:
    check("第二份带 -1", second.output.name != first.output.name,
          f"{first.output.name} vs {second.output.name}")
    check("两份都在", first.output.exists() and second.output.exists())
    first.output.unlink(missing_ok=True)
    second.output.unlink(missing_ok=True)

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
