"""`pptx-editable` 的图片与矢量图形还原（1.52.0 第 7 批①）。

以前这条路只搬文字：位图整层丢失、矢量图形全丢，转出来的幻灯片只剩字。
现在按「底层先铺」补齐：位图原样搬进来（JPEG 不重编码），单条闭合矩形还原
成能改色改线宽的真 RECTANGLE，其余路径聚块后裁剪成透明 PNG 兜底。

断言全部落在产物的形状结构上——位图字节、形状类型、填充色、位置、层序，
不看日志，也不靠"看起来像"。
"""

from __future__ import annotations

import hashlib
import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

fitz = pytest.importorskip("pymupdf")
pptx = pytest.importorskip("pptx")

from pptx.enum.shapes import MSO_SHAPE_TYPE  # noqa: E402
from pptx.util import Emu  # noqa: E402

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402

PICTURE = MSO_SHAPE_TYPE.PICTURE
AUTO = MSO_SHAPE_TYPE.AUTO_SHAPE


def convert(src: Path, out: Path) -> object:
    job = Job(sources=[src], target_format=Format("pptx-editable", "document"))
    return DocumentEngine().run(job, {}, out)


def build_pdf(path: Path, draw) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    draw(page)
    doc.save(str(path))
    doc.close()
    return path


def jpeg_bytes(width: int = 64, height: int = 48) -> bytes:
    """造一张真 JPEG（带条纹，避免纯色图被当成空白）。"""
    from PIL import Image  # noqa: PLC0415

    image = Image.new("RGB", (width, height))
    pixels = image.load()
    for y in range(height):
        for x in range(width):
            pixels[x, y] = ((x * 4) % 256, (y * 5) % 256, 128)
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=90)
    return buffer.getvalue()


def shapes_of(path: Path):
    return list(pptx.Presentation(str(path)).slides[0].shapes)


def pictures(shapes):
    return [s for s in shapes if s.shape_type == PICTURE]


def autoshapes(shapes):
    return [s for s in shapes if s.shape_type == AUTO]


class TestBitmap:
    def test_bitmap_is_reembedded_not_redrawn(self, tmp_path: Path) -> None:
        raw = jpeg_bytes()
        digest = hashlib.sha256(raw).hexdigest()

        def draw(page):
            page.insert_text((72, 60), "图注文字", fontsize=16, fontname="china-s")
            page.insert_image(fitz.Rect(72, 80, 272, 230), stream=raw)

        src = build_pdf(tmp_path / "bitmap.pdf", draw)
        out = tmp_path / "bitmap-可编辑.pptx"
        result = convert(src, out)
        assert result.ok, result.error

        pics = pictures(shapes_of(out))
        assert len(pics) == 1, [s.shape_type for s in shapes_of(out)]
        # JPEG 原样搬入：重编码会掉画质，字节哈希就必须一致
        assert hashlib.sha256(pics[0].image.blob).hexdigest() == digest
        assert pics[0].image.content_type == "image/jpeg"
        # 落位与 PDF 里的插入矩形一致（±1pt）
        assert abs(Emu(pics[0].left).pt - 72.0) < 1.0
        assert abs(Emu(pics[0].top).pt - 80.0) < 1.0
        assert abs(Emu(pics[0].width).pt - 200.0) < 1.5
        assert abs(Emu(pics[0].height).pt - 150.0) < 1.5

    def test_bitmap_sits_below_text(self, tmp_path: Path) -> None:
        raw = jpeg_bytes()

        def draw(page):
            page.insert_image(fitz.Rect(72, 300, 272, 450), stream=raw)
            page.insert_text((72, 60), "压在图上的字", fontsize=16, fontname="china-s")

        src = build_pdf(tmp_path / "layer.pdf", draw)
        out = tmp_path / "layer-可编辑.pptx"
        assert convert(src, out).ok
        shapes = shapes_of(out)
        texts = [i for i, s in enumerate(shapes)
                 if s.has_text_frame and s.text_frame.text.strip()]
        pics = [i for i, s in enumerate(shapes) if s.shape_type == PICTURE]
        assert pics and texts
        # PowerPoint 的叠放顺序就是创建顺序：底图必须比文字先建，否则字被盖住
        assert max(pics) < min(texts), (pics, texts)


class TestVector:
    def test_filled_rectangle_becomes_editable_shape(self, tmp_path: Path) -> None:
        def draw(page):
            page.insert_text((72, 60), "色块说明", fontsize=16, fontname="china-s")
            page.draw_rect(fitz.Rect(100, 150, 300, 260),
                           color=None, fill=(0.95, 0.85, 0.2), width=0)

        src = build_pdf(tmp_path / "rect.pdf", draw)
        out = tmp_path / "rect-可编辑.pptx"
        result = convert(src, out)
        assert result.ok, result.error

        shapes = shapes_of(out)
        rects = [s for s in autoshapes(shapes)
                 if s.auto_shape_type == pptx.enum.shapes.MSO_SHAPE.RECTANGLE]
        assert len(rects) == 1, [s.shape_type for s in shapes]
        shape = rects[0]
        # 颜色要能改：填充是实色 F2D933，不是贴图的一部分
        assert str(shape.fill.fore_color.rgb) == "F2D933"
        assert abs(Emu(shape.left).pt - 100.0) < 1.0
        assert abs(Emu(shape.top).pt - 150.0) < 1.0
        assert abs(Emu(shape.width).pt - 200.0) < 1.5
        assert abs(Emu(shape.height).pt - 110.0) < 1.5

    def test_stroked_rectangle_keeps_line(self, tmp_path: Path) -> None:
        def draw(page):
            page.insert_text((72, 60), "线框", fontsize=16, fontname="china-s")
            page.draw_rect(fitz.Rect(120, 200, 320, 280), color=(0, 0, 0), width=2)

        src = build_pdf(tmp_path / "stroke.pdf", draw)
        out = tmp_path / "stroke-可编辑.pptx"
        assert convert(src, out).ok
        rects = [s for s in autoshapes(shapes_of(out))
                 if s.auto_shape_type == pptx.enum.shapes.MSO_SHAPE.RECTANGLE]
        assert len(rects) == 1
        assert str(rects[0].line.color.rgb) == "000000"
        assert abs(rects[0].line.width.pt - 2.0) < 0.3

    def test_curves_are_clipped_to_picture(self, tmp_path: Path) -> None:
        """椭圆/折线没有对应的 PPT 形状语义，退回裁剪贴图，但视觉不能丢。"""

        def draw(page):
            page.insert_text((72, 60), "插画页", fontsize=16, fontname="china-s")
            page.draw_oval(fitz.Rect(90, 150, 250, 300), color=(0.2, 0.4, 0.9),
                           fill=(0.9, 0.95, 1.0), width=1.5)
            points = [(280 + i * 20, 280 - (i % 4) * 15) for i in range(8)]
            page.draw_polyline(points, color=(0.8, 0.1, 0.1), width=2)

        src = build_pdf(tmp_path / "curve.pdf", draw)
        out = tmp_path / "curve-可编辑.pptx"
        result = convert(src, out)
        assert result.ok, result.error

        pics = pictures(shapes_of(out))
        assert pics, [s.shape_type for s in shapes_of(out)]
        # 曲线聚成「若干块」裁剪贴图（网格相邻的会并成一块，隔得远就分开），
        # 关键是不能退化成整页截图：每块都远小于页面，且都是透明底 PNG
        for pic in pics:
            assert pic.image.content_type == "image/png"
            assert Emu(pic.width).pt < 400, Emu(pic.width).pt
        covered = (min(Emu(p.left).pt for p in pics),
                   max(Emu(p.left + p.width).pt for p in pics))
        assert covered[0] <= 95 and covered[1] >= 400, covered

    def test_clip_picture_does_not_repeat_text(self, tmp_path: Path) -> None:
        """裁剪贴图取自「抹掉文字」的副本：文字只在文本框里出现一次。"""

        def draw(page):
            page.insert_text((72, 60), "这句话只该出现一次", fontsize=16,
                             fontname="china-s")
            page.draw_oval(fitz.Rect(90, 150, 250, 300), color=(0.2, 0.4, 0.9),
                           width=1.5)

        src = build_pdf(tmp_path / "noecho.pdf", draw)
        out = tmp_path / "noecho-可编辑.pptx"
        assert convert(src, out).ok
        shapes = shapes_of(out)
        texts = [s.text_frame.text.strip() for s in shapes
                 if s.has_text_frame and s.text_frame.text.strip()]
        assert texts.count("这句话只该出现一次") == 1, texts
        # 贴图必须在文本框之下，否则即使抹得不干净也会盖住可编辑文字
        idx_text = [i for i, s in enumerate(shapes)
                    if s.has_text_frame and s.text_frame.text.strip()]
        idx_pic = [i for i, s in enumerate(shapes) if s.shape_type == PICTURE]
        assert max(idx_pic) < min(idx_text), (idx_pic, idx_text)


class TestNoRegression:
    def test_table_lines_do_not_become_big_picture(self, tmp_path: Path) -> None:
        """表格线已经用真表格画过，不许再贴一层大图把线描粗一遍。"""

        def draw(page):
            page.insert_text((72, 60), "表格页", fontsize=16, fontname="china-s")
            cells = [["甲", "乙", "丙"], ["1", "2", "3"], ["4", "5", "6"]]
            left, top, col_w, row_h = 72.0, 110.0, 100.0, 30.0
            for r in range(len(cells) + 1):
                y = top + r * row_h
                page.draw_line((left, y), (left + 3 * col_w, y), width=0.8)
            for c in range(4):
                x = left + c * col_w
                page.draw_line((x, top), (x, top + 3 * row_h), width=0.8)
            for r, row in enumerate(cells):
                for c, text in enumerate(row):
                    page.insert_text((left + c * col_w + 6,
                                      top + r * row_h + row_h * 0.68),
                                     text, fontsize=11, fontname="china-s")

        src = build_pdf(tmp_path / "table.pdf", draw)
        out = tmp_path / "table-可编辑.pptx"
        result = convert(src, out)
        assert result.ok, result.error
        shapes = shapes_of(out)
        assert any(getattr(s, "has_table", False) for s in shapes)
        for pic in pictures(shapes):
            assert Emu(pic.width).pt < 300, Emu(pic.width).pt

    def test_text_still_editable_alongside_graphics(self, tmp_path: Path) -> None:
        raw = jpeg_bytes()

        def draw(page):
            page.insert_text((72, 60), "仍然可编辑", fontsize=20, fontname="china-s")
            page.insert_image(fitz.Rect(72, 320, 200, 420), stream=raw)
            page.draw_rect(fitz.Rect(300, 320, 420, 420), color=None,
                           fill=(0.2, 0.8, 0.4), width=0)

        src = build_pdf(tmp_path / "mixed.pdf", draw)
        out = tmp_path / "mixed-可编辑.pptx"
        assert convert(src, out).ok
        shapes = shapes_of(out)
        boxes = [s for s in shapes if s.has_text_frame and s.text_frame.text.strip()]
        assert [b.text_frame.text.strip() for b in boxes] == ["仍然可编辑"]
        assert boxes[0].text_frame.paragraphs[0].runs[0].font.size.pt == 20.0
        assert pictures(shapes) and autoshapes(shapes)
