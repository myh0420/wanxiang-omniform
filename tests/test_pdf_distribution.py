"""批次 56：纯图 PDF / 多页拼长图 / 四周加白边 的引擎级测试。"""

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

TMP = ROOT / ".runtime" / "temp" / "test_pdf_distribution"

PREFIX = "pdfdist_test"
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


def make_pdf(path: Path, pages: int, size=(500, 700), text="Batch 56 body",
             rotation: int = 0) -> Path:
    doc = pymupdf.open()
    for index in range(pages):
        page = doc.new_page(width=size[0], height=size[1])
        page.insert_text((50, 80), f"{text} {index + 1}", fontsize=14)
        if rotation:
            page.set_rotation(rotation)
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

print("=== 1. pdf-rasterize ===")
result, out = run(SRC, "pdf-rasterize", {"raster_dpi": "96"})
check("纯图 PDF 完成", result.ok, getattr(result, "error", ""))
check("产物名带 -纯图", out.name == f"{PREFIX}_源-纯图.pdf", out.name)
ras = pymupdf.open(str(out)) if out else pymupdf.open()
check("页数不变", ras.page_count == 3, str(ras.page_count))
check("纸张尺寸保持原样",
      abs(ras[0].rect.width - 500) < 0.6 and abs(ras[0].rect.height - 700) < 0.6,
      str(ras[0].rect))
check("每页一张图", len(ras[0].get_images()) == 1, str(ras[0].get_images()))
check("文字层已消失（不可复制）", ras[0].get_text().strip() == "",
      repr(ras[0].get_text()[:20]))
pix = ras[0].get_pixmap(dpi=96)
check("渲染后仍有可见内容",
      len({pix.pixel(x, y) for x in range(0, pix.width, 7)
           for y in range(0, pix.height, 7)}) > 1)
ras.close()

result, out = run(SRC, "pdf-rasterize", {"raster_dpi": "96",
                                          "raster_color": "gray"})
check("灰度模式完成", result.ok, getattr(result, "error", ""))
gray = pymupdf.open(str(out)) if out else pymupdf.open()
gpix = gray[0].get_pixmap(dpi=48)
samples = [gpix.pixel(x, y) for x in range(0, gpix.width, 11)
           for y in range(0, gpix.height, 11)]
check("灰度图 R=G=B",
      all(pix[0] == pix[1] == pix[2] for pix in samples), str(samples[:3]))
gray.close()

result, out = run(SRC, "pdf-rasterize", {"raster_dpi": "30"})
check("精度越界时报错", not result.ok and "72-600" in result.error, result.error)
result, out = run(SRC, "pdf-rasterize", {"raster_color": "cmyk"})
check("色彩模式非法时报错",
      not result.ok and "rgb / gray" in result.error, result.error)

print("\n=== 2. pdf-longimage ===")
result, out = run(SRC, "pdf-longimage", {"long_dpi": "72", "long_gap": "10"})
check("长图完成", result.ok, getattr(result, "error", ""))
check("产物名带 -长图", out.name == f"{PREFIX}_源-长图.png", out.name)
check("产物是单张图片文件", out.is_file(), str(out))
width, height = (0, 0)
if out and out.is_file():
    with Image.open(out) as im:
        width, height = im.size
check("宽度按页宽换算", abs(width - 500) < 8, str(width))
check("高度是三页加两道间距", abs(height - (700 * 3 + 20)) < 24, str(height))
ink_rows = gap_rows = 0
if out and out.is_file() and width:
    with Image.open(out) as im:
        rgb = im.convert("RGB")
        body = rgb.crop((40, 60, min(width, 260), 110))
        ink_rows = sum(1 for pixel in body.getdata() if pixel != (255, 255, 255))
        seam = rgb.crop((0, 700, width, 720))
        gap_rows = sum(1 for pixel in seam.getdata() if pixel != (255, 255, 255))
check("首页正文区有内容", ink_rows > 20, str(ink_rows))
check("页与页之间是白色间距", gap_rows == 0, str(gap_rows))

result, out = run(SRC, "pdf-longimage",
                  {"long_dpi": "72", "long_gap": "0",
                   "long_max_height": "2000"})
check("超过高度上限时切成目录", result.ok, getattr(result, "error", ""))
check("产物变成文件夹", out.is_dir(), str(out))
parts = sorted(p.name for p in out.glob("*.png")) if out else []
check("分片按序号命名", parts == ["01.png", "02.png"], str(parts))

result, out = run(SRC, "pdf-longimage", {"long_dpi": "999"})
check("精度越界时报错", not result.ok and "72-300" in result.error, result.error)
result, out = run(SRC, "pdf-longimage", {"long_max_height": "100"})
check("最大高度越界时报错",
      not result.ok and "2000-40000" in result.error, result.error)

print("\n=== 3. pdf-margin ===")
result, out = run(SRC, "pdf-margin", {"margin_size": "10"})
check("加边完成", result.ok, getattr(result, "error", ""))
check("产物名带 -加边", out.name == f"{PREFIX}_源-加边.pdf", out.name)
mar = pymupdf.open(str(out)) if out else pymupdf.open()
mm = 72 / 25.4
check("长宽各加两个边距",
      abs(mar[0].rect.width - (500 + 20 * mm)) < 1.2
      and abs(mar[0].rect.height - (700 + 20 * mm)) < 1.2,
      str(mar[0].rect))
check("文字层保留", "Batch 56 body 1" in mar[0].get_text(),
      repr(mar[0].get_text()[:40]))
edges = mar[0].get_pixmap(dpi=50)
check("左上角是白边", edges.pixel(1, 1) == (255, 255, 255),
      str(edges.pixel(1, 1)))
check("右下角是白边",
      edges.pixel(edges.width - 2, edges.height - 2) == (255, 255, 255),
      str(edges.pixel(edges.width - 2, edges.height - 2)))
mar.close()

result, out = run(SRC, "pdf-margin",
                  {"margin_size": "10", "margin_gutter": "8"})
check("装订边完成", result.ok, getattr(result, "error", ""))
gut = pymupdf.open(str(out)) if out else pymupdf.open()
check("装订边只加在左侧",
      abs(gut[0].rect.width - (500 + 28 * mm)) < 1.5
      and abs(gut[0].rect.height - (700 + 20 * mm)) < 1.2,
      str(gut[0].rect))
_, raw_media = gut.xref_get_key(gut[0].xref, "MediaBox")
_, raw_crop = gut.xref_get_key(gut[0].xref, "CropBox")
media_box = [float(v) for v in (raw_media or "").strip("[] ").split()]
if raw_crop and raw_crop != "null":
    crop_box = [float(v) for v in raw_crop.strip("[] ").split()]
else:
    crop_box = list(media_box)      # 没有 CropBox 时默认等于 MediaBox
check("原始 CropBox 落在 MediaBox 内",
      crop_box[0] >= media_box[0] - 0.01 and crop_box[2] <= media_box[2] + 0.01
      and crop_box[1] >= media_box[1] - 0.01
      and crop_box[3] <= media_box[3] + 0.01,
      f"{raw_crop} / {raw_media}")
gut.close()

result, out = run(SRC, "pdf-margin", {"margin_size": "0", "margin_gutter": "0"})
check("边距全 0 时报错", not result.ok and "不会有变化" in result.error,
      result.error)
result, out = run(SRC, "pdf-margin", {"margin_size": "88"})
check("边距越界时报错", not result.ok and "0-50" in result.error, result.error)

print("\n=== 4. 旋转页与英文产物名 ===")
ROT = make_pdf(TMP / f"{PREFIX}_旋转.pdf", 2, rotation=90)
result, out = run(ROT, "pdf-rasterize", {"raster_dpi": "96"})
rot = pymupdf.open(str(out)) if out else pymupdf.open()
check("旋转页渲染后仍是横向 A4 比例",
      rot[0].rect.width > rot[0].rect.height, str(rot[0].rect))
rot.close()
result, out = run(ROT, "pdf-margin", {"margin_size": "5"})
check("旋转页加边不报错", result.ok, getattr(result, "error", ""))

result, out = run(SRC, "pdf-rasterize", {"raster_dpi": "96"}, language="en")
check("英文下产物名本地化",
      out.name == f"{PREFIX}_源-image-only.pdf", out.name)
result, out = run(SRC, "pdf-longimage", {"long_dpi": "72"}, language="ar")
check("阿拉伯语下产物名本地化",
      out.name == f"{PREFIX}_源-صورة طويلة.png", out.name)

print("\n=== 5. 加密与非法输入 ===")
SEC = TMP / f"{PREFIX}_加密.pdf"
doc = pymupdf.open(str(SRC))
doc.save(str(SEC), encryption=pymupdf.PDF_ENCRYPT_AES_256,
         user_pw="u", owner_pw="o")
doc.close()
result, _ = run(SEC, "pdf-rasterize", {})
check("加密 PDF 提示先解密",
      not result.ok and "已加密" in result.error, result.error)

EMPTY = TMP / f"{PREFIX}_空白.pdf"
doc = pymupdf.open()
doc.new_page(width=400, height=500)
doc.save(str(EMPTY))
doc.close()
result, out = run(EMPTY, "pdf-longimage", {"long_dpi": "72"})
check("单页也能出长图", result.ok, getattr(result, "error", ""))

print("\n=== 6. 目标注册 ===")
targets = [fmt.ext for fmt in svc.targets_for(SRC)]
check("PDF 目标含三个新工具",
      {"pdf-rasterize", "pdf-longimage", "pdf-margin"} <= set(targets),
      str(targets[-6:]))

print(f"\n结果：{passed} 通过，{failed} 失败")
for leftover in TMP.glob(f"{PREFIX}_*"):
    try:
        if leftover.is_dir():
            shutil.rmtree(leftover, ignore_errors=True)
        else:
            leftover.unlink()
    except OSError:
        pass
sys.exit(0 if failed == 0 else 1)
