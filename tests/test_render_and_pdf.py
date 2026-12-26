"""I7 / D6：SVG 渲染与表格直出 PDF 不再依赖 LibreOffice。

这两条以前都是"绕路"：
- SVG → JPG/WebP 走 SVG → PNG → JPG/WebP（PNG 无损，绕路本身无质量损失）；
  真正的问题是没有 LibreOffice 的机器连 SVG → PNG 都做不了。
- CSV / JSON → PDF 走 → XLSX → LibreOffice → PDF，同样卡在 LibreOffice。

现在 SVG 用 PyMuPDF 的内置 SVG 解释器兜底，二维表用 PyMuPDF 直接排版，
两条路都不需要外部程序；LibreOffice 在时仍然优先用（对复杂 SVG 更稳）。
"""

from __future__ import annotations

import csv
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

pytest.importorskip("pymupdf")

from domain.model import Format, Job  # noqa: E402
from infrastructure.engines import document as document_module  # noqa: E402
from infrastructure.engines.document import DocumentEngine  # noqa: E402
from infrastructure.engines.tabular import DataEngine  # noqa: E402

SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" width="200" height="100">'
    '<rect x="10" y="10" width="180" height="80" fill="#3366cc"/>'
    '<text x="20" y="60" font-size="20" fill="#ffffff">Hi</text></svg>'
)


def svg_file(tmp_path: Path) -> Path:
    src = tmp_path / "logo.svg"
    src.write_text(SVG, encoding="utf-8")
    return src


@pytest.mark.parametrize("target", ["png", "pdf"])
def test_svg_renders_without_libreoffice(tmp_path: Path, monkeypatch,
                                        target: str) -> None:
    monkeypatch.setattr(document_module, "_find_soffice", lambda: None)
    src = svg_file(tmp_path)
    out = tmp_path / f"logo.{target}"
    job = Job(sources=[src], target_format=Format(target, "document"))
    result = DocumentEngine().convert_svg_to_png(job, src, out) \
        if target == "png" else DocumentEngine().convert_svg_to_pdf(job, src, out)
    assert result.ok, result.error
    assert out.stat().st_size > 0


def test_svg_builtin_respects_dpi(tmp_path: Path) -> None:
    src = svg_file(tmp_path)
    engine = DocumentEngine()
    small = tmp_path / "small.png"
    large = tmp_path / "large.png"
    job_small = Job(sources=[src], target_format=Format("png", "document"),
                    preset={"dpi": "72"})
    job_large = Job(sources=[src], target_format=Format("png", "document"),
                    preset={"dpi": "288"})
    assert engine._svg_render_builtin(job_small, src, small, "png").ok
    assert engine._svg_render_builtin(job_large, src, large, "png").ok
    import pymupdf

    width_small = pymupdf.Pixmap(str(small)).width
    width_large = pymupdf.Pixmap(str(large)).width
    assert width_large > width_small * 2


def test_svg_broken_file_reports_both_paths(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(document_module, "_find_soffice", lambda: None)
    src = tmp_path / "broken.svg"
    src.write_text("<svg><rect", encoding="utf-8")
    out = tmp_path / "broken.png"
    job = Job(sources=[src], target_format=Format("png", "document"))
    result = DocumentEngine().convert_svg_to_png(job, src, out)
    assert not result.ok
    assert not out.exists()


def write_csv(path: Path, rows: list[list[str]]) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        csv.writer(handle).writerows(rows)
    return path


def test_csv_to_pdf_has_table_and_pagination(tmp_path: Path) -> None:
    import pymupdf

    rows = [["序号", "名称", "备注"]]
    rows += [[str(i), f"行{i}", "一段足够长的中文备注，用来看折行与列宽分配是否合理"]
             for i in range(1, 61)]
    src = write_csv(tmp_path / "big.csv", rows)
    out = tmp_path / "big.pdf"
    job = Job(sources=[src], target_format=Format("pdf", "data"))
    result = DataEngine().run(job, {"src_ext": "csv"}, out)
    assert result.ok, result.error

    doc = pymupdf.open(str(out))
    assert doc.page_count >= 2
    first = doc.load_page(0).get_text()
    second = doc.load_page(1).get_text()
    assert "序号" in first
    assert "序号" in second          # 表头每页重复
    assert "行60" in second
    assert "折行" in first


def test_json_to_pdf_uses_headers(tmp_path: Path) -> None:
    import json

    import pymupdf

    src = tmp_path / "data.json"
    src.write_text(json.dumps([
        {"城市": "天津", "人口": 1364},
        {"城市": "北京", "人口": 2189},
    ], ensure_ascii=False), encoding="utf-8")
    out = tmp_path / "data.pdf"
    job = Job(sources=[src], target_format=Format("pdf", "data"))
    result = DataEngine().run(job, {"src_ext": "json"}, out)
    assert result.ok, result.error
    text = pymupdf.open(str(out)).load_page(0).get_text()
    assert "天津" in text and "2189" in text


def test_pdf_landscape_and_font_size(tmp_path: Path) -> None:
    import pymupdf

    src = write_csv(tmp_path / "small.csv", [["a", "b"], ["1", "2"]])
    out = tmp_path / "wide.pdf"
    job = Job(sources=[src], target_format=Format("pdf", "data"),
              preset={"pdf_landscape": "true", "pdf_font_size": "12"})
    result = DataEngine().run(job, {"src_ext": "csv"}, out)
    assert result.ok, result.error
    page = pymupdf.open(str(out)).load_page(0)
    assert page.rect.width > page.rect.height


def test_pdf_bad_font_size_is_reported(tmp_path: Path) -> None:
    src = write_csv(tmp_path / "small.csv", [["a"], ["1"]])
    out = tmp_path / "small.pdf"
    job = Job(sources=[src], target_format=Format("pdf", "data"),
              preset={"pdf_font_size": "40"})
    result = DataEngine().run(job, {"src_ext": "csv"}, out)
    assert not result.ok
    assert "字号" in (result.error or "")


def test_csv_pdf_is_declared_direct() -> None:
    """数据源选 PDF 必须是直连（一跳到 PDF），否则又会退回 xlsx + LibreOffice。"""
    from plugins.data import DataConverter

    converter = DataConverter(detector=None, engine=None, storage=None)
    targets = {t.ext for t in converter.supported_targets(Format("csv", "data"))}
    assert "pdf" in targets
    # PDF 目标在别的域里登记成 document，这里按扩展名放行，类别不参与判断
    assert converter.supports(Format("csv", "data"), Format("pdf", "document"))
    assert not converter.supports(Format("ics", "data"), Format("pdf", "document"))
