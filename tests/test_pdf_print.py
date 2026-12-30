"""批次 57：多页 TIFF / 缩略图总览 / 出血裁切标记 的引擎级测试。"""

from __future__ import annotations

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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_print"

PREFIX = "pdfprint_test"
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


def make_pdf(path: Path, pages: int, size=(500, 700), text="Batch 57 body",
             cropbox: bool = False) -> Path:
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((50, 80), f"{text} {index + 1}", fontsize=14)
        page.draw_rect(pymupdf.Rect(50, 120, 220, 200), color=(0, 0, 0))
        if cropbox:
            page.set_cropbox(pymupdf.Rect(10, 10, size[0] - 10, size[1] - 10))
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
        sources: list[Path] | None = None, language: str = "zh-CN"):
    """走真实服务流程，返回 (结果对象, 产物路径)。"""
    job_id = svc.convert(sources or [src], Format(target, "document"),
                         preset=preset or {}, language=language)
    svc.wait_all()
    job = svc.status(job_id)
    result = Out(job)
    return result, Path(result.output) if result.output else None


SRC = make_pdf(TMP / f"{PREFIX}_源.pdf", 3)
CROP_SRC = make_pdf(TMP / f"{PREFIX}_裁切源.pdf", 2, cropbox=True)

print("=== 1. pdf-to-tiff ===")
result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "200"})
check("多页 TIFF 完成", result.ok, result.error)
check("产物名带 -多页 且扩展名 .tiff",
      out.name == f"{PREFIX}_源-多页.tiff", out.name)
frames = 0
size = (0, 0)
mode = ""
dpi = (0, 0)
if out and out.is_file():
    with Image.open(out) as im:
        frames = getattr(im, "n_frames", 1)
        size = im.size
        mode = im.mode
        dpi = tuple(int(round(v)) for v in im.info.get("dpi", (0, 0)))
check("帧数等于页数", frames == 3, str(frames))
check("像素宽度按 200 DPI 换算", abs(size[0] - 1389) <= 2, str(size))
check("像素高度按 200 DPI 换算", abs(size[1] - 1944) <= 3, str(size))
check("默认色彩为 RGB", mode == "RGB", mode)
check("DPI 元信息写入文件", dpi == (200, 200), str(dpi))

result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "150", "tiff_color": "gray"})
check("灰度 TIFF 完成", result.ok, result.error)
gray_mode = ""
gray_frames = 0
if out and out.is_file():
    with Image.open(out) as im:
        gray_mode = im.mode
        gray_frames = getattr(im, "n_frames", 1)
check("灰度是单通道 L", gray_mode == "L", gray_mode)
check("灰度同样保留全部帧", gray_frames == 3, str(gray_frames))

result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "150", "tiff_color": "bw"})
check("二值 TIFF 完成", result.ok, result.error)
bw_mode = ""
bw_comp = ""
bw_colors = set()
if out and out.is_file():
    with Image.open(out) as im:
        bw_mode = im.mode
        bw_comp = str(im.info.get("compression", ""))
        bw_colors = {pixel for pixel in im.convert("L").getdata()}
check("二值模式是 1", bw_mode == "1", bw_mode)
check("二值只有黑白两种值", bw_colors <= {0, 255}, str(sorted(bw_colors)[:5]))
check("bw 默认压缩为 group4", "group4" in bw_comp.lower(), bw_comp)

result, out = run(SRC, "pdf-to-tiff",
                  {"tiff_dpi": "150", "tiff_color": "rgb",
                   "tiff_compress": "group4"})
check("rgb 配 group4 被拒绝",
      not result.ok and "group4" in result.error, result.error)
result, out = run(SRC, "pdf-to-tiff",
                  {"tiff_dpi": "150", "tiff_compress": "none"})
check("不压缩也能导出", result.ok, result.error)

result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "100"})
check("精度低于 150 报错", not result.ok and "150-600" in result.error,
      result.error)
result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "1200"})
check("精度高于 600 报错", not result.ok and "150-600" in result.error,
      result.error)
result, out = run(SRC, "pdf-to-tiff", {"tiff_color": "cmyk"})
check("色彩非法报错", not result.ok and "rgb / gray / bw" in result.error,
      result.error)
result, out = run(SRC, "pdf-to-tiff", {"tiff_compress": "zip"})
check("压缩名非法报错", not result.ok and "lzw / group4 / none" in result.error,
      result.error)

result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "150", "pages": "2"})
check("指定页码只导一帧", result.ok, result.error)
only = 0
if out and out.is_file():
    with Image.open(out) as im:
        only = getattr(im, "n_frames", 1)
check("页码过滤生效", only == 1, str(only))
result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "150", "pages": "9"})
check("页码越界报错", not result.ok and "9" in result.error, result.error)

result, out = run(SRC, "pdf-to-tiff", {"tiff_dpi": "150"}, language="en")
check("英文产物名 -multi-page",
      out.name == f"{PREFIX}_源-multi-page.tiff", out.name)

print("\n=== 2. pdf-thumbnails ===")
result, out = run(SRC, "pdf-thumbnails")
check("缩略图总览完成", result.ok, result.error)
check("产物名带 -缩略图 且为 png",
      out.name == f"{PREFIX}_源-缩略图.png", out.name)
tb_size = (0, 0)
white_ratio = 0.0
border_ink = 0
if out and out.is_file():
    with Image.open(out) as im:
        tb_size = im.size
        rgb = im.convert("RGB")
        data = list(rgb.getdata())
        white_ratio = sum(1 for p in data if p == (255, 255, 255)) / len(data)
        # 边框画在格子左上角外一像素处：x = 间距 - 1
        top_left = rgb.crop((11, 11, 13, 60))
        border_ink = sum(1 for p in top_left.get_flattened_data()
                         if p != (255, 255, 255))
# 3 页、4 列 → 1 行：宽 4*220+5*12，高 220*700/500+2*12
check("画布宽度按列数与间距算", tb_size[0] == 4 * 220 + 5 * 12, str(tb_size))
check("画布高度按行数与间距算", tb_size[1] == 308 + 2 * 12, str(tb_size))
check("底色是白的", white_ratio > 0.8, f"{white_ratio:.2f}")
check("每个格子有边框", border_ink > 0, str(border_ink))

result, out = run(SRC, "pdf-thumbnails", {"thumb_cols": "2",
                                          "thumb_width": "160",
                                          "thumb_gap": "20"})
check("两列缩略图完成", result.ok, result.error)
tb2 = (0, 0)
if out and out.is_file():
    with Image.open(out) as im:
        tb2 = im.size
check("两列三页排两行", tb2[1] == 2 * int(round(160 * 700 / 500)) + 3 * 20,
      str(tb2))
check("两列宽度正确", tb2[0] == 2 * 160 + 3 * 20, str(tb2))

result, out = run(SRC, "pdf-thumbnails", {"thumb_cols": "9"})
check("列数越界报错", not result.ok and "1-8" in result.error, result.error)
result, out = run(SRC, "pdf-thumbnails", {"thumb_width": "40"})
check("宽度越界报错", not result.ok and "80-600" in result.error, result.error)
result, out = run(SRC, "pdf-thumbnails", {"thumb_gap": "1"})
check("间距越界报错", not result.ok and "4-40" in result.error, result.error)
result, out = run(SRC, "pdf-thumbnails", language="en")
check("英文产物名 -thumbnails",
      out.name == f"{PREFIX}_源-thumbnails.png", out.name)

print("\n=== 3. pdf-crop-marks ===")
result, out = run(SRC, "pdf-crop-marks",
                  {"marks_bleed": "3", "marks_length": "5",
                   "marks_offset": "3"})
check("裁切标记完成", result.ok, result.error)
check("产物名带 -裁切标记",
      out.name == f"{PREFIX}_源-裁切标记.pdf", out.name)
outer_pt = (3 + 3 + 5) / 25.4 * 72
marks = pymupdf.open(str(out)) if out else pymupdf.open()
check("页数不变", marks.page_count == 3, str(marks.page_count))
first = marks[0]
check("页面四边各外扩一次",
      abs(first.rect.width - (500 + 2 * outer_pt)) < 0.3
      and abs(first.rect.height - (700 + 2 * outer_pt)) < 0.3, str(first.rect))
raw_media = marks.xref_get_key(first.xref, "MediaBox")[1]
numbers = [float(v) for v in raw_media.strip("[] ").split()]
check("MediaBox 原生值同步外扩",
      abs(numbers[0] + outer_pt) < 0.3 and abs(numbers[2] - (500 + outer_pt)) < 0.3,
      raw_media)
base_drawings = 0
src_doc = pymupdf.open(str(SRC))
base_drawings = len(src_doc[0].get_drawings())
src_doc.close()
check("每页新增 8 条裁切线（原有图形之外）",
      len(first.get_drawings()) == base_drawings + 8,
      f"{len(first.get_drawings())} vs {base_drawings} + 8")
pix = first.get_pixmap(dpi=72)
corner_ink = 0
for x in range(2, 30):
    for y in range(2, 30):
        if pix.pixel(x, y) != (255, 255, 255):
            corner_ink += 1
check("左上角外侧确实画了线", corner_ink > 0, str(corner_ink))
center_ink = 0
mid_x, mid_y = int(first.rect.width / 2), int(first.rect.height / 2)
for x in range(mid_x - 6, mid_x + 6):
    for y in range(mid_y - 60, mid_y + 60):
        if pix.pixel(x, y) != (255, 255, 255):
            center_ink += 1
check("页面中间没有多余的线", center_ink == 0, str(center_ink))
marks.close()

result, out = run(SRC, "pdf-crop-marks", {"marks_bleed": "0",
                                          "marks_length": "8",
                                          "marks_offset": "0"})
check("零出血也能加标记", result.ok, result.error)
tight = pymupdf.open(str(out)) if out else pymupdf.open()
check("零出血时页面只外扩标记长度",
      abs(tight[0].rect.width - (500 + 2 * 8 / 25.4 * 72)) < 0.3,
      str(tight[0].rect))
tight.close()

result, out = run(CROP_SRC, "pdf-crop-marks", {"marks_bleed": "2"})
check("带 CropBox 的文件可处理", result.ok, result.error)
crop_doc = pymupdf.open(str(out)) if out else pymupdf.open()
crop_raw = crop_doc.xref_get_key(crop_doc[0].xref, "CropBox")
check("CropBox 一并外扩", crop_raw[0] == "array", str(crop_raw))
check("CropBox 比原裁切框大",
      float(crop_raw[1].strip("[] ").split()[2]) > 490, crop_raw[1])
crop_doc.close()

result, out = run(SRC, "pdf-crop-marks", {"marks_length": "0"})
check("标记长度 0 报错",
      not result.ok and "标记长度必须大于 0" in result.error, result.error)
result, out = run(SRC, "pdf-crop-marks", {"marks_bleed": "30"})
check("出血越界报错", not result.ok and "0-20" in result.error, result.error)
result, out = run(SRC, "pdf-crop-marks", {"marks_offset": "abc"})
check("距离非数字报错", not result.ok and "必须是数字" in result.error,
      result.error)
result, out = run(SRC, "pdf-crop-marks", language="en")
check("英文产物名 -crop-marks",
      out.name == f"{PREFIX}_源-crop-marks.pdf", out.name)

print(f"\n结果：{passed} 通过，{failed} 失败")
sys.exit(1 if failed else 0)
