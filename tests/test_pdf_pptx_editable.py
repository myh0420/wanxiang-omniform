"""`pptx-editable`（PDF 文字层 → 可编辑 PPTX）的行为校验。

这条链路的价值全在「还原出来的字能不能改」上：文本框真的存在、字号/颜色
是 PDF 里的真值、位置对得上，而不是把页面拍成图片塞进幻灯片。所以断言
都落在产物结构上，不看日志。纯图 PDF 必须明确失败——交出一堆空白幻灯片
是最难被发现的那种坏结果。
"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

fitz = pytest.importorskip("pymupdf")
pptx = pytest.importorskip("pptx")

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402


def make_pdf(path: Path, *, image_only_page: bool = False) -> Path:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 90), "万象 OmniForm 可编辑测试", fontsize=22,
                     fontname="china-s")
    page.insert_text((72, 130), "Latin line, size 12", fontsize=12,
                     fontname="helv", color=(0.1, 0.2, 0.8))
    if image_only_page:
        page2 = doc.new_page(width=595, height=842)
        page2.draw_rect(fitz.Rect(80, 80, 400, 300), color=(0, 0, 0),
                        fill=(0.85, 0.85, 0.85))
    doc.save(str(path))
    doc.close()
    return path


def convert(src: Path, out: Path) -> object:
    engine = DocumentEngine()
    job = Job(sources=[src], target_format=Format("pptx-editable", "document"))
    return engine.run(job, {}, out)


def test_text_layer_becomes_editable_boxes(tmp_path: Path) -> None:
    src = make_pdf(tmp_path / "text.pdf")
    out = tmp_path / "text-可编辑.pptx"
    result = convert(src, out)
    assert result.ok, result.error
    assert out.is_file() and out.stat().st_size > 0

    prs = pptx.Presentation(str(out))
    assert len(prs.slides) == 1
    # 画布按页面 pt 精确换算，不套 4:3 / 16:9 模板
    assert prs.slide_width == int(595 * 12700)
    assert prs.slide_height == int(842 * 12700)

    boxes = [s for s in prs.slides[0].shapes
             if s.has_text_frame and s.text_frame.text.strip()]
    assert len(boxes) == 2, [b.text_frame.text for b in boxes]

    title = next(b for b in boxes if "万象" in b.text_frame.text)
    run = title.text_frame.paragraphs[0].runs[0]
    assert run.font.size.pt == 22.0
    assert str(run.font.color.rgb) == "000000"
    # 插入点在 (72, 90) 基线；框顶要落在基线之上、且横向对齐左边界
    left_pt = pptx.util.Emu(title.left).pt
    top_pt = pptx.util.Emu(title.top).pt
    assert 60 <= left_pt <= 90, left_pt
    assert 55 <= top_pt <= 90, top_pt

    latin = next(b for b in boxes if "Latin" in b.text_frame.text)
    lrun = latin.text_frame.paragraphs[0].runs[0]
    assert lrun.font.size.pt == 12.0
    assert str(lrun.font.color.rgb) == "1A33CC"


def test_image_only_pdf_fails_loudly(tmp_path: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.draw_rect(fitz.Rect(100, 100, 400, 300), fill=(0.9, 0.9, 0.9))
    src = tmp_path / "image.pdf"
    doc.save(str(src))
    doc.close()

    result = convert(src, tmp_path / "image-可编辑.pptx")
    assert not result.ok
    assert "没有文字层" in result.error
    assert not (tmp_path / "image-可编辑.pptx").exists()


def test_page_without_text_falls_back_to_picture(tmp_path: Path) -> None:
    src = make_pdf(tmp_path / "mixed.pdf", image_only_page=True)
    out = tmp_path / "mixed-可编辑.pptx"
    result = convert(src, out)
    assert result.ok, result.error
    prs = pptx.Presentation(str(out))
    assert len(prs.slides) == 2
    second = prs.slides[1].shapes
    # 1.51.0 起无文字页不再一律整页拍图：能拿到的矢量矩形会还原成可改色的
    # 形状，位图原样搬进来；只有连这些都没有的真空页才退回整页图片。
    assert any(
        shape.shape_type in (13, 1) for shape in second
    ), [s.shape_type for s in second]
    assert not any(
        shape.has_text_frame and shape.text_frame.text.strip() for shape in second
    )


def test_blank_page_still_gets_a_picture(tmp_path: Path) -> None:
    """真空页（无文字、无图形、无位图）仍铺页面图片，不留纯白幻灯片。"""
    doc = fitz.open()
    first = doc.new_page(width=595, height=842)
    first.insert_text((72, 90), "首页有字", fontsize=18, fontname="china-s")
    doc.new_page(width=595, height=842)  # 第二页彻底空白
    src = tmp_path / "blank.pdf"
    doc.save(str(src))
    doc.close()

    out = tmp_path / "blank-可编辑.pptx"
    result = convert(src, out)
    assert result.ok, result.error
    prs = pptx.Presentation(str(out))
    second = prs.slides[1].shapes
    assert any(shape.shape_type == 13 for shape in second), [s.shape_type for s in second]


def test_encrypted_pdf_is_rejected(tmp_path: Path) -> None:
    src = make_pdf(tmp_path / "plain.pdf")
    locked = tmp_path / "locked.pdf"
    doc = fitz.open(str(src))
    doc.save(str(locked), encryption=fitz.PDF_ENCRYPT_AES_256,
             owner_pw="owner", user_pw="user")
    doc.close()

    result = convert(locked, tmp_path / "locked-可编辑.pptx")
    assert not result.ok
    assert "加密" in result.error


def make_table_pdf(path: Path) -> Path:
    """造一份带线 3×3 表格的 PDF（含一段标题文字作对照）。"""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "销售汇总", fontsize=18, fontname="china-s")
    cells = [["地区", "销量", "占比"], ["华北", "1200", "32%"], ["华东", "1850", "48%"]]
    left, top, col_w, row_h = 72.0, 110.0, 120.0, 28.0
    for r in range(len(cells) + 1):
        y = top + r * row_h
        page.draw_line((left, y), (left + len(cells[0]) * col_w, y), width=0.8)
    for c in range(len(cells[0]) + 1):
        x = left + c * col_w
        page.draw_line((x, top), (x, top + len(cells) * row_h), width=0.8)
    for r, row in enumerate(cells):
        for c, text in enumerate(row):
            page.insert_text(
                (left + c * col_w + 6, top + r * row_h + row_h * 0.68),
                text, fontsize=11, fontname="china-s",
            )
    doc.save(str(path))
    doc.close()
    return path


def test_line_table_becomes_real_pptx_table(tmp_path: Path) -> None:
    """带线表格要还原成真正的 PowerPoint 表格，而不是一堆散乱文本框。"""
    src = make_table_pdf(tmp_path / "table.pdf")
    out = tmp_path / "table-可编辑.pptx"
    result = convert(src, out)
    assert result.ok, result.error

    prs = pptx.Presentation(str(out))
    tables = [s for s in prs.slides[0].shapes if getattr(s, "has_table", False)]
    assert len(tables) == 1, [s.shape_type for s in prs.slides[0].shapes]

    tbl = tables[0].table
    assert len(tbl.rows) == 3, len(tbl.rows)
    assert len(tbl.columns) == 3, len(tbl.columns)
    got = [[tbl.cell(r, c).text.strip() for c in range(3)] for r in range(3)]
    assert got == [["地区", "销量", "占比"], ["华北", "1200", "32%"], ["华东", "1850", "48%"]], got

    # 列宽按 PDF 里的真实单元格边界（三列均 120pt），不是按 bbox 均分的巧合值
    for col in tbl.columns:
        assert abs(pptx.util.Emu(col.width).pt - 120.0) < 0.5, pptx.util.Emu(col.width).pt

    # 首行当表头加粗，正文不加粗
    head = tbl.cell(0, 0).text_frame.paragraphs[0].runs[0]
    body = tbl.cell(1, 0).text_frame.paragraphs[0].runs[0]
    assert bool(head.font.bold) is True
    assert not bool(body.font.bold)

    # 表格左上角与 PDF 里的表格位置一致
    assert abs(pptx.util.Emu(tables[0].left).pt - 72.0) < 1.0
    assert abs(pptx.util.Emu(tables[0].top).pt - 110.0) < 1.0

    # 表格里的字不能再被重复画成文本框
    texts = [s.text_frame.text.strip() for s in prs.slides[0].shapes
             if s.has_text_frame and s.text_frame.text.strip()]
    assert not any("华东" in t or "1850" in t for t in texts), texts
    assert any("销售汇总" in t for t in texts), texts


def test_plain_page_gets_no_invented_table(tmp_path: Path) -> None:
    """纯文字页不许凭空长表格：表格识别只对真表格生效。"""
    src = make_pdf(tmp_path / "plain2.pdf")
    out = tmp_path / "plain2-可编辑.pptx"
    result = convert(src, out)
    assert result.ok, result.error
    prs = pptx.Presentation(str(out))
    assert not any(getattr(s, "has_table", False) for s in prs.slides[0].shapes)


def test_target_registered_everywhere() -> None:
    from infrastructure import detector, output_naming  # noqa: PLC0415
    from plugins.document import DocumentConverter  # noqa: PLC0415

    pseudo = detector.PSEUDO_TARGETS if hasattr(detector, "PSEUDO_TARGETS") else None
    if pseudo is None:
        # 伪目标表在模块内是私有名字，直接从源码里核对，避免为测试改名
        source = (ROOT / "src" / "infrastructure" / "detector.py").read_text(
            encoding="utf-8")
        assert '"pptx-editable": Format(' in source
    else:
        assert "pptx-editable" in pseudo

    naming = (ROOT / "src" / "infrastructure" / "output_naming.py").read_text(
        encoding="utf-8")
    assert '"pptx_editable": "可编辑"' in naming
    assert output_naming.output_suffix("zh-CN", "pptx_editable") == "-可编辑"

    plugin_src = (ROOT / "src" / "plugins" / "document.py").read_text(
        encoding="utf-8")
    assert 'Format("pptx-editable", DOCUMENT)' in plugin_src
    assert 'job.primary_source, "pptx", name=name("pptx_editable", "可编辑")' in plugin_src

    engine_src = (ROOT / "src" / "infrastructure" / "engines" / "document.py").read_text(
        encoding="utf-8")
    assert 'if target_ext == "pptx-editable":' in engine_src

    cli_src = (ROOT / "src" / "interfaces" / "cli.py").read_text(encoding="utf-8")
    assert '"pptx-editable": "document"' in cli_src

    # 插件对外声明的目标列表里也要有，否则 Web/CLI 都选不到
    plugin = DocumentConverter(None, None, None)
    targets = [fmt.ext for fmt in plugin.supported_targets(Format("pdf", "document"))]
    assert "pptx-editable" in targets
