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
    assert any(shape.shape_type == 13 for shape in second), "纯图页应放页面图片"
    assert not any(
        shape.has_text_frame and shape.text_frame.text.strip() for shape in second
    )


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
