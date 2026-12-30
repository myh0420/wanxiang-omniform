"""批次 63：图片按目标体积压缩的引擎级测试。"""

from __future__ import annotations

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_image_target"

PREFIX = "imgsize_test"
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


def make_photo(path: Path, size=(2200, 1600), quality: int = 96) -> Path:
    """造一张有细节的照片样张：平滑渐变 + 细纹，避免纯色把体积压得过小。"""
    img = Image.new("RGB", size)
    px = img.load()
    for y in range(0, size[1], 2):
        for x in range(0, size[0], 2):
            r = (x * 255) // size[0]
            g = (y * 255) // size[1]
            b = 128 + (40 if (x // 7 + y // 11) % 2 else -40)
            px[x, y] = (r, g, max(0, min(255, b)))
    img.save(path, quality=quality)
    img.close()
    return path


def make_noise(path: Path, size=(4000, 2800)) -> Path:
    """满幅噪点：几乎不可压缩，用来验证「真压不到」时会不会老实报错。"""
    noise = Image.effect_noise(size, 64).convert("RGB")
    noise.save(path, quality=96)
    noise.close()
    return path


def make_flat(path: Path) -> Path:
    img = Image.new("RGB", (600, 400), (30, 90, 160))
    img.save(path)
    img.close()
    return path


svc = build_service()


class Out:
    def __init__(self, job):
        self.ok = bool(job) and job.status == "done"
        self.error = (job.error if job else "") or ""
        self.output = job.output if job else None


def run(src: Path, target: str, preset: dict | None = None):
    job_id = svc.convert([src], Format(target, "image"), preset=preset or {})
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


PHOTO = make_photo(TMP / f"{PREFIX}_照片.jpg")
NOISE = make_noise(TMP / f"{PREFIX}_噪点.jpg")
FLAT = make_flat(TMP / f"{PREFIX}_纯色.png")
PHOTO_KB = PHOTO.stat().st_size / 1024

print("=== 1. JPEG 压到目标体积 ===")
check("样张本身足够大", PHOTO_KB > 200, f"{PHOTO_KB:.0f} KB")
result, out = run(PHOTO, "jpg", {"target_kb": "60"})
check("压到 60 KB 完成", result.ok, result.error)
if result.ok:
    size_kb = out.stat().st_size / 1024
    check("产物不超过 60 KB", size_kb <= 60, f"{size_kb:.1f} KB")
    with Image.open(out) as got:
        check("产物可正常打开", got.width > 100 and got.height > 100,
              str(got.size))
    check("比原图小得多", size_kb < PHOTO_KB / 2,
          f"{size_kb:.1f} vs {PHOTO_KB:.0f}")

result, out = run(PHOTO, "jpg", {"target_kb": "12"})
check("更苛刻的 12 KB 也能完成", result.ok, result.error)
if result.ok:
    check("12 KB 产物达标", out.stat().st_size <= 12 * 1024,
          f"{out.stat().st_size / 1024:.1f} KB")

result, out = run(PHOTO, "jpg", {"target_kb": "6"})
check("极限的 6 KB 也压得下去", result.ok, result.error)
if result.ok:
    check("6 KB 产物达标", out.stat().st_size <= 6 * 1024,
          f"{out.stat().st_size / 1024:.1f} KB")

print("=== 2. WebP / PNG ===")
result, out = run(PHOTO, "webp", {"target_kb": "40"})
check("WebP 压到 40 KB 完成", result.ok, result.error)
if result.ok:
    check("WebP 产物达标", out.stat().st_size <= 40 * 1024,
          f"{out.stat().st_size / 1024:.1f} KB")

result, out = run(FLAT, "png", {"target_kb": "20"})
check("PNG 减色压到 20 KB 完成", result.ok, result.error)
if result.ok:
    check("PNG 产物达标", out.stat().st_size <= 20 * 1024,
          f"{out.stat().st_size / 1024:.1f} KB")
    with Image.open(out) as got:
        check("PNG 仍是 PNG", got.format == "PNG", str(got.format))

print("=== 3. 与长边配合 ===")
result, out = run(PHOTO, "jpg", {"target_kb": "80", "max_edge": "800"})
check("长边 + 目标体积可同时用", result.ok, result.error)
if result.ok:
    with Image.open(out) as got:
        check("长边不超 800", max(got.size) <= 800, str(got.size))
    check("体积达标", out.stat().st_size <= 80 * 1024,
          f"{out.stat().st_size / 1024:.1f} KB")

print("=== 4. 达不到目标时如实报错 ===")
result, out = run(NOISE, "jpg", {"target_kb": "6"})
check("满幅噪点压不到 6 KB 时失败", not result.ok, result.error)
check("错误里给出能做到的最小体积",
      "做不到" in result.error and "KB" in result.error, result.error)
check("错误里给出下一步建议",
      "WebP" in result.error or "长边" in result.error, result.error)
check("失败时不留下半成品", out is None, str(out))

print("=== 5. 参数与目标校验 ===")
result, _ = run(PHOTO, "jpg", {"target_kb": "3"})
check("低于 6 KB 被拒绝",
      not result.ok and "6-204800" in result.error, result.error)

result, _ = run(PHOTO, "jpg", {"target_kb": "abc"})
check("非数字被拒绝",
      not result.ok and "整数" in result.error, result.error)

result, _ = run(PHOTO, "pdf", {"target_kb": "50"})
check("PDF 目标被明确拒绝",
      not result.ok and "只对" in result.error, result.error)

result, _ = run(FLAT, "gif", {"target_kb": "50"})
check("GIF 静态图也被拒绝",
      not result.ok and "只对" in result.error, result.error)

result, _ = run(PHOTO, "ico", {"target_kb": "20"})
check("ICO 目标被拒绝",
      not result.ok and "只对" in result.error, result.error)

print("=== 6. 不带参数时行为不变 ===")
result, out = run(PHOTO, "jpg", {})
check("不给目标体积照常转换", result.ok, result.error)
if result.ok:
    check("默认质量产物比压过的更大",
          out.stat().st_size > 60 * 1024,
          f"{out.stat().st_size / 1024:.0f} KB")

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(0 if failed == 0 else 1)
