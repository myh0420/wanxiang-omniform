"""PDF → DOCX 的表格 / 图片 / 标题保真：把「已经能做到」用回归钉住。

这一套的价值不是证明新功能，而是防止 pdf2docx 升级或参数漂移时静默退化：
带线表格、无边框（纯对齐）表格、内嵌图片、PDF 大纲回填标题、纯扫描页。

跑法：python tests/test_pdf_docx_fidelity.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

import pymupdf as fitz  # noqa: E402

from infrastructure.engines.document import DocumentEngine  # noqa: E402

passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  通过  {name}")
    else:
        failed += 1
        print(f"  失败  {name}{('  ' + detail) if detail else ''}")


ROWS = [["品名", "规格", "数量", "单价", "金额"],
        ["铅笔", "HB", "20", "3.50", "70.00"],
        ["橡皮", "4B", "5", "2.00", "10.00"],
        ["尺子", "30cm", "2", "6.00", "12.00"]]
COLS = [72, 132, 212, 272, 332, 432]


def build_table_pdf(path: Path, border: bool, with_toc: bool = False) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "报价单", fontsize=16, fontname="china-s")
    top, row_h = 120, 22
    if border:
        for r in range(len(ROWS) + 1):
            y = top + r * row_h
            page.draw_line((COLS[0], y), (COLS[-1], y), width=0.7)
        for x in COLS:
            page.draw_line((x, top), (x, top + row_h * len(ROWS)), width=0.7)
    for r, row in enumerate(ROWS):
        for c, text in enumerate(row):
            page.insert_text((COLS[c] + 5, top + r * row_h + 15), text,
                             fontsize=10, fontname="china-s")
    if with_toc:
        doc.set_toc([[1, "报价单", 1]])
    doc.save(str(path))
    doc.close()


def build_image_pdf(path: Path, image: Path) -> None:
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_text((72, 80), "图册首页", fontsize=16, fontname="china-s")
    page.insert_image(fitz.Rect(72, 120, 372, 420), filename=str(image))
    page.insert_text((72, 470), "图注：品牌图标", fontsize=10, fontname="china-s")
    doc.save(str(path))
    doc.close()


def build_scan_pdf(path: Path, image: Path) -> None:
    """模拟扫描页：整页只有一张位图，没有任何文字层。"""
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    page.insert_image(fitz.Rect(40, 40, 555, 800), filename=str(image))
    doc.save(str(path))
    doc.close()


def convert(pdf: Path, out: Path) -> bool:
    res = DocumentEngine()._pdf_to_docx(pdf, out)  # noqa: SLF001
    ok = bool(getattr(res, "ok", False)) and out.exists() and out.stat().st_size > 0
    return ok


def image_relations(doc) -> int:
    return len([r for r in doc.part.rels.values() if "image" in r.reltype])


def main() -> int:
    from docx import Document

    icon = ROOT / "docs" / "brand" / "logo-icon-512.png"
    if not icon.exists():
        print(f"缺少样例图片：{icon}")
        return 1

    with tempfile.TemporaryDirectory(prefix="omni-docx-") as tmp:
        tmpdir = Path(tmp)

        print("[1] 带线表格：行列数与表头文字都还原")
        pdf = tmpdir / "有线.pdf"
        build_table_pdf(pdf, border=True)
        out = tmpdir / "有线.docx"
        check("转换成功", convert(pdf, out))
        if out.exists():
            d = Document(str(out))
            check("识别出 1 个表格", len(d.tables) == 1, str(len(d.tables)))
            if d.tables:
                t = d.tables[0]
                check("4 行 5 列", (len(t.rows), len(t.columns)) == (4, 5),
                      f"{len(t.rows)}×{len(t.columns)}")
                head = [c.text.strip() for c in t.rows[0].cells]
                check("表头是中文原文", head == ROWS[0], str(head))
                body = [c.text.strip() for c in t.rows[1].cells]
                check("首行数据正确", body == ROWS[1], str(body))
            texts = "".join(p.text for p in d.paragraphs)
            check("标题段落没乱码", "报价单" in texts, texts[:60])

        print("[2] 无边框表格（只有对齐）：仍按表格还原")
        pdf = tmpdir / "无线.pdf"
        build_table_pdf(pdf, border=False)
        out = tmpdir / "无线.docx"
        check("转换成功", convert(pdf, out))
        if out.exists():
            d = Document(str(out))
            check("识别出 1 个表格", len(d.tables) == 1, str(len(d.tables)))
            if d.tables:
                head = [c.text.strip() for c in d.tables[0].rows[0].cells]
                check("表头正确", head == ROWS[0], str(head))

        print("[3] 内嵌图片：进 docx 且包内有图片关系")
        pdf = tmpdir / "图册.pdf"
        build_image_pdf(pdf, icon)
        out = tmpdir / "图册.docx"
        check("转换成功", convert(pdf, out))
        if out.exists():
            d = Document(str(out))
            check("至少 1 张内联图片", len(d.inline_shapes) >= 1, str(len(d.inline_shapes)))
            check("包内有图片关系", image_relations(d) >= 1, str(image_relations(d)))
            texts = "".join(p.text for p in d.paragraphs)
            check("图注文字保留", "图注" in texts, texts[:80])

        print("[4] PDF 大纲 → Word 标题样式")
        pdf = tmpdir / "大纲.pdf"
        build_table_pdf(pdf, border=True, with_toc=True)
        out = tmpdir / "大纲.docx"
        check("转换成功", convert(pdf, out))
        if out.exists():
            d = Document(str(out))
            heads = [p for p in d.paragraphs
                     if p.style is not None and p.style.name.startswith("Heading")]
            check("回填出 Heading 段落", bool(heads),
                  str([p.text[:10] for p in d.paragraphs]))
            if heads:
                check("标题文字是「报价单」", "报价单" in heads[0].text, heads[0].text[:20])

        print("[5] 纯扫描页（无文字层）：不报错，图进 docx")
        pdf = tmpdir / "扫描.pdf"
        build_scan_pdf(pdf, icon)
        out = tmpdir / "扫描.docx"
        check("转换成功", convert(pdf, out))
        if out.exists():
            d = Document(str(out))
            check("图片进包", image_relations(d) >= 1, str(image_relations(d)))
            check("没有造出表格", len(d.tables) == 0, str(len(d.tables)))

        print("[6] 坏输入：不是 PDF 时给出可读结果而不是崩掉")
        broken = tmpdir / "坏.pdf"
        broken.write_bytes(b"not a pdf at all")
        out = tmpdir / "坏.docx"
        res = DocumentEngine()._pdf_to_docx(broken, out)  # noqa: SLF001
        failed_clean = (not getattr(res, "ok", True)) or not out.exists()
        check("失败或产物为空，且不抛异常", failed_clean,
              getattr(res, "message", "")[:120])

    print(f"\n合计 {passed + failed} 项，失败 {failed} 项")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
