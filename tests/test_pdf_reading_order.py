"""多栏页面阅读顺序：`layout.order_blocks` 与 PDF → TXT 的端到端校验。

要证的是两件事：
1. 双栏页面的块顺序是「左栏自上而下，再右栏自上而下」，不是内容流那种乱跳；
2. 单栏/判断不出来的页面一律返回 None，让调用方保持原样——改了顺序就是回归。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

fitz = pytest.importorskip("pymupdf")

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines import layout  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402

PAGE_W = 595.0
LEFT_X = (72.0, 272.0)
RIGHT_X = (323.0, 523.0)


def block(text: str, x0: float, y0: float, x1: float, y1: float) -> dict:
    """按 get_text("dict") 的真实结构造一个文字块。"""
    return {
        "type": 0,
        "bbox": (x0, y0, x1, y1),
        "lines": [{
            "spans": [{"text": text, "size": 11.0, "font": "SimSun"}],
            "bbox": (x0, y0, x1, y1),
        }],
    }


def two_column_blocks() -> list[dict]:
    """内容流顺序故意乱：左1、右1、左2、右2、左3、右3。"""
    ys = [(100, 130), (150, 180), (200, 230)]
    out = []
    for i, (y0, y1) in enumerate(ys, 1):
        out.append(block(f"左{i}", LEFT_X[0], y0, LEFT_X[1], y1))
        out.append(block(f"右{i}", RIGHT_X[0], y0, RIGHT_X[1], y1))
    return out


def texts(ordered: list[tuple[dict, dict]]) -> list[str]:
    return [layout.line_text(line) for _block, line in ordered]


def test_reading_order_puts_left_column_first() -> None:
    ordered = layout.order_lines(two_column_blocks(), PAGE_W)
    assert ordered is not None
    assert texts(ordered) == ["左1", "左2", "左3", "右1", "右2", "右3"]


def test_full_width_heading_splits_the_bands() -> None:
    blocks = [
        block("右1", RIGHT_X[0], 200, RIGHT_X[1], 230),
        block("通栏标题", 72, 80, 523, 110),      # 横跨两栏
        block("左1", LEFT_X[0], 120, LEFT_X[1], 150),
        block("右2", RIGHT_X[0], 240, RIGHT_X[1], 270),
        block("左2", LEFT_X[0], 160, LEFT_X[1], 190),
        block("右3", RIGHT_X[0], 280, RIGHT_X[1], 310),
        block("左3", LEFT_X[0], 210, LEFT_X[1], 240),
    ]
    ordered = layout.order_lines(blocks, PAGE_W)
    assert ordered is not None
    # 标题之前只有它自己；标题之后先左栏三段、再右栏三段
    assert texts(ordered) == ["通栏标题", "左1", "左2", "左3", "右1", "右2", "右3"]


def test_single_column_returns_none() -> None:
    """单栏必须返回 None：调用方据此保持 PDF 原顺序，不引入行为变化。"""
    blocks = [block(f"段{i}", 72, 90 * i, 523, 90 * i + 60) for i in range(1, 6)]
    assert layout.order_lines(blocks, PAGE_W) is None


def test_too_few_blocks_returns_none() -> None:
    assert layout.order_lines([block("一段", 72, 100, 523, 140)], PAGE_W) is None


def test_block_spanning_gap_is_treated_as_full_width() -> None:
    """哪怕一块很窄，只要它横跨栏缝就得当通栏块，否则会被塞进某一栏里。"""
    blocks = two_column_blocks()
    blocks.append(block("跨缝脚注", 200, 400, 400, 430))
    ordered = layout.order_lines(blocks, PAGE_W)
    assert ordered is not None
    assert texts(ordered)[-1] == "跨缝脚注"


def test_no_block_is_lost() -> None:
    blocks = two_column_blocks()
    ordered = layout.order_lines(blocks, PAGE_W)
    assert ordered is not None
    assert sorted(texts(ordered)) == sorted(layout.block_text(b) for b in blocks)


def make_two_column_pdf(path: Path) -> Path:
    """造一份真·双栏 PDF，内容流顺序故意是左右交替插进去的。"""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 70), "双栏排版阅读顺序测试", fontsize=18, fontname="china-s")
    for i, y in enumerate((110, 160, 210), 1):
        page.insert_text((72, y), f"L{i} left column line", fontsize=11, fontname="helv")
        page.insert_text((323, y), f"R{i} right column line", fontsize=11, fontname="helv")
    doc.save(str(path))
    doc.close()
    return path


def test_pdf_to_txt_orders_two_columns(tmp_path: Path) -> None:
    src = make_two_column_pdf(tmp_path / "two-col.pdf")
    out = tmp_path / "two-col.txt"
    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("txt", "text"))
    result = engine.run(job, {}, out)
    assert result.ok, result.error

    body = out.read_text(encoding="utf-8")
    left = [body.index(f"L{i}") for i in range(1, 4)]
    right = [body.index(f"R{i}") for i in range(1, 4)]
    assert left == sorted(left), body
    assert right == sorted(right), body
    assert max(left) < min(right), f"左栏应整段排在右栏之前：\n{body}"


def test_pdf_to_pptx_keeps_columns_apart(tmp_path: Path) -> None:
    """多栏页转可编辑 PPTX：左右两栏不能塞进同一个文本框，位置也不能跑。"""
    pptx = pytest.importorskip("pptx")
    src = make_two_column_pdf(tmp_path / "two-col.pdf")
    out = tmp_path / "two-col.pptx"
    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("pptx-editable", "document"))
    result = engine.run(job, {}, out)
    assert result.ok, result.error

    slide = pptx.Presentation(str(out)).slides[0]
    boxes = [
        shape for shape in slide.shapes
        if shape.has_text_frame and shape.text_frame.text.strip()
    ]
    texts = [shape.text_frame.text.replace("\n", "") for shape in boxes]
    merged = [text for text in texts if "L1" in text and "R1" in text]
    assert not merged, f"左右两栏被合并进一个文本框：{merged}"
    for text in ("L1", "R1"):
        box = next(shape for shape, t in zip(boxes, texts, strict=False)
                   if t.startswith(text))
        left = box.left / 12700
        assert left <= 90 if text.startswith("L") else left >= 300, (text, left)
        # 宽度不能横跨整页（那等于把栏缝也吃进去了）
        assert box.width / 12700 < 250, (text, box.width / 12700)


def test_two_column_text_is_not_a_table(tmp_path: Path) -> None:
    """双栏文字页不能凭空变成表格。

    PyMuPDF 的表格识别会把「左栏文字 + 栏缝 + 右栏文字」当成一张无框线表格，
    一旦信了它，整页文字就被塞进单元格里。没有网格线就必须退回文本框。
    """
    pptx = pytest.importorskip("pptx")
    src = make_two_column_pdf(tmp_path / "two-col.pdf")
    out = tmp_path / "two-col.pptx"
    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("pptx-editable", "document"))
    result = engine.run(job, {}, out)
    assert result.ok, result.error

    slide = pptx.Presentation(str(out)).slides[0]
    tables = [shape for shape in slide.shapes if getattr(shape, "has_table", False)]
    assert not tables, "双栏文字被误判成表格"


def test_pdf_to_txt_single_column_unchanged(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    for i, y in enumerate((90, 130, 170), 1):
        page.insert_text((72, y), f"P{i} single column paragraph", fontsize=11,
                         fontname="helv")
    src = tmp_path / "one-col.pdf"
    doc.save(str(src))
    doc.close()

    out = tmp_path / "one-col.txt"
    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("txt", "text"))
    result = engine.run(job, {}, out)
    assert result.ok, result.error
    body = out.read_text(encoding="utf-8")
    positions = [body.index(f"P{i}") for i in range(1, 4)]
    assert positions == sorted(positions), body
