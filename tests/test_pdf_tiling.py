"""批次 60：大幅面分块打印 / 拼贴示意 / 镜像出血 的引擎级测试。"""

from __future__ import annotations

import math
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

import pymupdf  # noqa: E402
from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_pdf_tiling"

PREFIX = "pdftile_test"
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


def make_poster(path: Path, pages: int = 1) -> Path:
    """A1 幅面样张：594x841mm，铺满底色，方便看镜像出血。"""
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=1684, height=2384)
        page.draw_rect(pymupdf.Rect(0, 0, 1684, 2384), color=None,
                       fill=(0.96, 0.93, 0.86))
        page.insert_text((120, 200), f"POSTER {index + 1}", fontsize=90,
                         color=(0.1, 0.2, 0.5))
    doc.save(str(path))
    doc.close()
    return path


def make_small(path: Path) -> Path:
    """比 A4 小的页面：300x400pt，用来验证“只放大、不缩小”。"""
    doc = pymupdf.open()
    page = doc.new_page(width=300, height=400)
    page.insert_text((40, 60), "SMALL", fontsize=20)
    doc.save(str(path))
    doc.close()
    return path


svc = build_service()


class Out:
    def __init__(self, job):
        self.ok = bool(job) and job.status == "done"
        self.error = (job.error if job else "") or ""
        self.output = job.output if job else None


def run(src: Path, target: str, preset: dict | None = None,
        language: str = "zh-CN"):
    job_id = svc.convert([src], Format(target, "document"),
                         preset=preset or {}, language=language)
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


POSTER = make_poster(TMP / f"{PREFIX}_海报.pdf", 2)
SINGLE = make_poster(TMP / f"{PREFIX}_单页.pdf", 1)
SMALL = make_small(TMP / f"{PREFIX}_小页.pdf")

print("=== 1. pdf-tile-poster 分块打印 ===")
result, out = run(SINGLE, "pdf-tile-poster")
check("分块打印完成", result.ok, result.error)
check("产物名带 -分块打印",
      out.name == f"{PREFIX}_单页-分块打印.pdf", out.name)
tiles = pymupdf.open(str(out)) if out else pymupdf.open()
check("A1 切成 3x3 共 9 块", tiles.page_count == 9, str(tiles.page_count))
check("每块都是 A4 纸面",
      abs(tiles[0].rect.width - 595) < 0.5
      and abs(tiles[0].rect.height - 842) < 0.5, str(tiles[0].rect))
check("首页正文进入首块", "POSTER 1" in tiles[0].get_text(),
      repr(tiles[0].get_text()[:30]))
check("默认四角画十字（首页 drawing 不少于 8 条）",
      len(tiles[0].get_drawings()) >= 8, str(len(tiles[0].get_drawings())))
last_pix = tiles[8].get_pixmap(dpi=36)
check("末块也有内容（右下角不是空页）",
      last_pix.samples != b"\xff" * len(last_pix.samples),
      f"{last_pix.width}x{last_pix.height}")
tiles.close()

result, out = run(POSTER, "pdf-tile-poster", {"tile_marks": "number"})
check("两份页面各切 9 块", result.ok and pymupdf.open(str(out)).page_count == 18,
      result.error or str(out))
number_pages = pymupdf.open(str(out))
text_last = number_pages[8].get_text()
check("number 模式写入行列号", "R3C3" in text_last and "3x3" in text_last,
      repr(text_last[:40]))
number_pages.close()

result, out = run(SINGLE, "pdf-tile-poster", {"tile_marks": "none"})
none_pages = pymupdf.open(str(out)) if out else pymupdf.open()
check("none 模式不画标记", len(none_pages[0].get_drawings()) <= 1,
      str(len(none_pages[0].get_drawings())))
none_pages.close()

result, out = run(SINGLE, "pdf-tile-poster", {"tile_overlap": "20"})
wide = pymupdf.open(str(out)) if out else pymupdf.open()
check("重叠 20mm 时块数变成 4x3=12", wide.page_count == 12,
      str(wide.page_count))
wide.close()

result, out = run(SINGLE, "pdf-tile-poster", {"tile_overlap": "0"})
tight = pymupdf.open(str(out)) if out else pymupdf.open()
check("重叠 0 时仍是 3x3", tight.page_count == 9, str(tight.page_count))
tight.close()

result, out = run(SMALL, "pdf-tile-poster")
small_pages = pymupdf.open(str(out)) if out else pymupdf.open()
check("小页只放大成 1 块", small_pages.page_count == 1, str(small_pages.page_count))
span = None
for block in small_pages[0].get_text("dict")["blocks"]:
    for line in block.get("lines", []):
        for item in line.get("spans", []):
            if item["text"].strip() == "SMALL":
                span = item["bbox"]
check("小页内容被等比放大",
      span is not None and (span[2] - span[0]) > 40 * 1.5,
      str(span))
source = pymupdf.open(str(SMALL))
source_span = None
for block in source[0].get_text("dict")["blocks"]:
    for line in block.get("lines", []):
        for item in line.get("spans", []):
            if item["text"].strip() == "SMALL":
                source_span = item["bbox"]
source.close()
expected = min(595 / 300, 842 / 400)
ratio = ((span[2] - span[0]) / (source_span[2] - source_span[0])
         if span and source_span else 0)
check("放大比例等于纸面短边适配比",
      abs(ratio - expected) < 0.02, f"{ratio:.3f} vs {expected:.3f}")
small_pages.close()

result, out = run(SINGLE, "pdf-tile-poster", {"tile_paper": "a3"})
a3 = pymupdf.open(str(out)) if out else pymupdf.open()
check("A3 纸面按块数最少的方向摆放（横向 1191x842）",
      a3.page_count > 0
      and {round(a3[0].rect.width), round(a3[0].rect.height)} == {1191, 842},
      str(a3[0].rect) if a3.page_count else "")
check("A1 对 A3 只需 6 块（横向更省纸）", a3.page_count == 6,
      str(a3.page_count))
a3.close()

result, out = run(SINGLE, "pdf-tile-poster", {"tile_paper": "b5"})
check("未知纸张被拒绝", not result.ok and "a3 / a4 / a5 / letter" in result.error,
      result.error)
result, out = run(SINGLE, "pdf-tile-poster", {"tile_overlap": "-1"})
check("重叠为负被拒绝", not result.ok and "0-20" in result.error, result.error)
result, out = run(SINGLE, "pdf-tile-poster", {"tile_marks": "dots"})
check("标记选项非法被拒绝",
      not result.ok and "cross / number / none" in result.error, result.error)
result, out = run(SINGLE, "pdf-tile-poster", language="en")
check("英文产物名 -tiles",
      out.name == f"{PREFIX}_单页-tiles.pdf", out.name)
result, out = run(SINGLE, "pdf-tile-poster", language="ar")
check("阿语产物名含切割字样",
      out is not None and "قطع" in out.name, out.name)

print("\n=== 2. pdf-tile-guide 拼贴示意 ===")
result, out = run(SINGLE, "pdf-tile-guide")
check("拼贴示意完成", result.ok, result.error)
check("产物名带 -拼贴示意",
      out.name == f"{PREFIX}_单页-拼贴示意.png", out.name)
guide = Image.open(out) if out else None
# 3 列 x 3 行：宽 = 16*2 + 3*220 + 2*10，高 = 16*2 + 34 + 3*(220*842/595) + 2*10 + 30
block_h = int(round(220 * 842 / 595))
expect_w = 32 + 3 * 220 + 2 * 10
expect_h = 32 + 34 + 3 * block_h + 2 * 10 + 30
check("示意图按 3 列 3 行排布",
      guide is not None and abs(guide.width - expect_w) <= 2,
      f"{guide.width if guide else 0} vs {expect_w}")
check("示意图高度含标题与页脚",
      guide is not None and abs(guide.height - expect_h) <= 2,
      f"{guide.height if guide else 0} vs {expect_h}")
if guide is not None:
    check("标题区不是空白",
          guide.convert("RGB").getpixel((20, 20)) != (255, 255, 255),
          str(guide.convert("RGB").getpixel((20, 20))))
    guide.close()

result, out = run(SINGLE, "pdf-tile-guide", {"guide_width": "120",
                                             "guide_overlap": "0"})
narrow = Image.open(out) if out else None
check("宽度参数生效",
      narrow is not None and narrow.width == 32 + 3 * 120 + 2 * 10,
      str(narrow.width if narrow else 0))
if narrow is not None:
    narrow.close()

result, out = run(SINGLE, "pdf-tile-guide", {"guide_width": "20"})
check("宽度下界被拒绝", not result.ok and "80-600" in result.error, result.error)
result, out = run(SINGLE, "pdf-tile-guide", {"guide_paper": "b5"})
check("示意纸张非法被拒绝",
      not result.ok and "a3 / a4 / a5 / letter" in result.error, result.error)
result, out = run(SINGLE, "pdf-tile-guide", language="en")
check("英文产物名 -tile-guide",
      out.name == f"{PREFIX}_单页-tile-guide.png", out.name)

print("\n=== 3. pdf-bleed-mirror 镜像出血 ===")
result, out = run(SINGLE, "pdf-bleed-mirror")
check("镜像出血完成", result.ok, result.error)
check("产物名带 -镜像出血",
      out.name == f"{PREFIX}_单页-镜像出血.pdf", out.name)
mirror = pymupdf.open(str(out)) if out else pymupdf.open()
bleed_pt = 3 * 72 / 25.4
check("纸面按出血四边外扩",
      abs(mirror[0].rect.width - (1684 + 2 * bleed_pt)) < 0.5,
      f"{mirror[0].rect.width:.1f} vs {1684 + 2 * bleed_pt:.1f}")
trim = mirror.xref_get_key(mirror[0].xref, "TrimBox")
check("写入 TrimBox（原纸面即成品线）",
      trim[0] == "array" and abs(
          float(trim[1].strip("[] ").split()[2]) - 1684) < 0.5, str(trim))
bleed_box = mirror.xref_get_key(mirror[0].xref, "BleedBox")
check("BleedBox 比成品线外扩",
      bleed_box[0] == "array" and float(
          bleed_box[1].strip("[] ").split()[0]) < -1, str(bleed_box))
pix = mirror[0].get_pixmap(dpi=72)
image = Image.frombytes("RGB", (pix.width, pix.height), pix.samples)
check("左上角出血区是镜像底色而不是白",
      image.getpixel((2, 2)) == (244, 237, 219), str(image.getpixel((2, 2))))
check("右下角出血区同样是镜像底色",
      image.getpixel((pix.width - 3, pix.height - 3)) == (244, 237, 219),
      str(image.getpixel((pix.width - 3, pix.height - 3))))
check("正文文字仍是可搜的矢量层",
      "POSTER 1" in mirror[0].get_text(),
      repr(mirror[0].get_text()[:30]))
mirror.close()

result, out = run(POSTER, "pdf-bleed-mirror", {"mirror_size": "5"})
multi = pymupdf.open(str(out)) if out else pymupdf.open()
check("多页同时处理", multi.page_count == 2, str(multi.page_count))
check("出血宽度参数生效",
      abs(multi[0].rect.width - (1684 + 2 * 5 * 72 / 25.4)) < 0.5,
      f"{multi[0].rect.width:.1f}")
multi.close()

result, out = run(SINGLE, "pdf-bleed-mirror", {"mirror_size": "0"})
check("出血为 0 被拒绝", not result.ok and "0.1-20" in result.error, result.error)
result, out = run(SINGLE, "pdf-bleed-mirror", {"mirror_size": "30"})
check("出血越界被拒绝", not result.ok and "0.1-20" in result.error, result.error)
result, out = run(SINGLE, "pdf-bleed-mirror", {"mirror_dpi": "100"})
check("精度越界被拒绝", not result.ok and "150-600" in result.error, result.error)
result, out = run(SINGLE, "pdf-bleed-mirror", language="en")
check("英文产物名 -mirror-bleed",
      out.name == f"{PREFIX}_单页-mirror-bleed.pdf", out.name)

print("\n=== 4. 网格算法自洽 ===")
sheet_w, sheet_h = 595.0, 842.0
overlap = 5 * 72 / 25.4
step = sheet_w - overlap
cols = max(1, math.ceil((1684 - overlap) / step))
rows = max(1, math.ceil((2384 - overlap) / (sheet_h - overlap)))
check("测试自算的网格与产物块数一致", cols * rows == 9, f"{cols}x{rows}")

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
