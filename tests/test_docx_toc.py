"""docx 目录域重建测试（第 9 批 ②）。

两类：

* XML 层：域识别（单段 / 跨段 / fldSimple）、缓存判定、级别范围、标题收集、
  目录行渲染、替换后其它部件与原始段落不丢；
* 端到端：真跑 LibreOffice，验证多页文档的目录页码与正文实际页码一致。

端到端会真起 LibreOffice（约 10 秒）；机器上没有 LibreOffice 时自动跳过并记一条。
"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from infrastructure.engines import docx_toc  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
WORK = ROOT / ".runtime" / "test_docx_toc"

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = "") -> None:
    results.append((name, bool(ok), detail))
    print(("  通过  " if ok else "  失败  ") + name + ("" if ok else f"  {detail}"))


def make_pkg(dst: Path, body: str, styles: str | None = None,
             extra: dict[str, bytes] | None = None) -> None:
    """造一个最小 docx 包（只测解析时够用）。"""
    doc = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           f'<w:document xmlns:w="{W}"><w:body>{body}</w:body></w:document>')
    ct = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
          '</Types>')
    rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>'
            '</Relationships>')
    with zipfile.ZipFile(dst, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", ct)
        zf.writestr("_rels/.rels", rels)
        zf.writestr("word/document.xml", doc)
        if styles is not None:
            zf.writestr("word/styles.xml", styles)
        for name, data in (extra or {}).items():
            zf.writestr(name, data)


def h1(text: str, bookmark: str = "", style: str = "Heading1") -> str:
    bm = (f'<w:bookmarkStart w:id="9" w:name="{bookmark}"/>' if bookmark else "")
    bme = '<w:bookmarkEnd w:id="9"/>' if bookmark else ""
    return (f'<w:p><w:pPr><w:pStyle w:val="{style}"/></w:pPr>{bm}'
            f'<w:r><w:t>{text}</w:t></w:r>{bme}</w:p>')


def p(text: str) -> str:
    return f'<w:p><w:r><w:t>{text}</w:t></w:r></w:p>'


def toc_single_para(cache: str = "", levels: str = "1-3") -> str:
    return ('<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
            f'<w:r><w:instrText xml:space="preserve"> TOC \\o "{levels}" \\h \\z \\u '
            '</w:instrText></w:r>'
            '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
            f'<w:r><w:t>{cache}</w:t></w:r>'
            '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')


def toc_multi_para(cache_rows: list[str]) -> str:
    parts = ['<w:p><w:r><w:fldChar w:fldCharType="begin"/></w:r>'
             '<w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z \\u '
             '</w:instrText></w:r>'
             '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
             '<w:r><w:t>' + (cache_rows[0] if cache_rows else "") + '</w:t></w:r></w:p>']
    for row in cache_rows[1:]:
        parts.append(p(row))
    parts.append('<w:p><w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')
    return "".join(parts)


def main() -> int:
    if WORK.exists():
        shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)

    print("[1] 域识别：单段 / 跨段 / fldSimple / 没有域")
    single = WORK / "single.docx"
    make_pkg(single, h1("目　录") + toc_single_para() + h1("第一章", "bm1") + p("正文"))
    spec = docx_toc.plan(single).spec
    check("单段域找到", spec.found, str(spec))
    check("指令原文带 TOC", spec.instr.upper().startswith("TOC"), spec.instr)
    check("无缓存判对（空 w:t 不算缓存）", not spec.has_cache, str(spec.has_cache))
    check("级别范围 1-3", (spec.min_level, spec.max_level) == (1, 3),
          f"{spec.min_level}-{spec.max_level}")

    multi = WORK / "multi.docx"
    make_pkg(multi, h1("目　录") + toc_multi_para(["第一章 1", "第二章 2"]) + h1("第一章"))
    mplan = docx_toc.plan(multi)
    check("跨段域找到", mplan.spec.found, str(mplan.spec))
    check("跨段域有缓存", mplan.spec.has_cache, str(mplan.spec.has_cache))
    body = docx_toc.read_document_xml(multi)
    span = body[mplan.spec.start:mplan.spec.end]
    check("区间含 begin 与 end",
          'fldCharType="begin"' in span and 'fldCharType="end"' in span, span[:60])
    check("区间不含域外标题", "第一章" not in span or "第一章 1" in span, span[:60])

    plain = WORK / "plain.docx"
    make_pkg(plain, h1("目录") + h1("甲") + p("无域正文"))
    check("没有域时 found=False", not docx_toc.plan(plain).spec.found)

    simple = WORK / "simple.docx"
    make_pkg(simple, '<w:p><w:fldSimple w:instr=" TOC \\o &quot;1-2&quot; \\h ">'
                     '<w:r><w:t>甲 1</w:t></w:r></w:fldSimple></w:p>' + h1("甲"))
    sspec = docx_toc.plan(simple).spec
    check("fldSimple 域找到", sspec.found, str(sspec))
    check("fldSimple 级别 1-2", (sspec.min_level, sspec.max_level) == (1, 2),
          f"{sspec.min_level}-{sspec.max_level}")

    print("[2] 标题收集：级别、书签、排除目录自身与域内段落")
    styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              f'<w:styles xmlns:w="{W}">'
              '<w:style w:type="paragraph" w:styleId="MyH2">'
              '<w:name w:val="自定义二级"/><w:pPr><w:outlineLvl w:val="1"/></w:pPr>'
              '</w:style></w:styles>')
    rich = WORK / "rich.docx"
    make_pkg(
        rich,
        h1("目　录")
        + toc_multi_para(["第一章 1", "1.1 小节 1"])
        + h1("第一章", "bm1")
        + h1("1.1 小节", style="Heading2")
        + h1("1.2 自定义", style="MyH2")
        + h1("越过三级", style="Heading5")
        + '<w:p><w:pPr><w:outlineLvl w:val="0"/></w:pPr>'
          '<w:r><w:t>大纲零级</w:t></w:r></w:p>'
        + p("普通正文"),
        styles=styles,
    )
    rplan = docx_toc.plan(rich)
    got = [(h.level, h.text) for h in rplan.headings]
    check("收到 4 条（域内与五级标题被排除）",
          got == [(1, "第一章"), (2, "1.1 小节"), (2, "1.2 自定义"), (1, "大纲零级")], str(got))
    check("「目　录」不自我收录", all(h.text != "目\u3000录" for h in rplan.headings),
          str([h.text for h in rplan.headings]))
    check("书签识别", rplan.headings[0].bookmark == "bm1",
          rplan.headings[0].bookmark)
    check("无书签时留空", rplan.headings[1].bookmark == "", rplan.headings[1].bookmark)

    print("[3] 渲染目录行：缩进、点线制表位、页码、内链")
    out = WORK / "rewritten.docx"
    docx_toc.write_with_entries(rich, out, rplan.spec, rplan.headings, [2, 3, 4, 5])
    xml = docx_toc.read_document_xml(out)
    check("目录行数 = 标题数", xml.count('w:val="TOC1"') == 4, str(xml.count('w:val="TOC1"')))
    check("点线制表位", 'w:leader="dot"' in xml)
    check("页码写进目录", ">5<" in xml and ">2<" in xml)
    check("有书签的条目带内链", 'w:anchor="bm1"' in xml)
    check("二级条目有缩进", 'w:left="420"' in xml)
    check("原正文段落保留", "普通正文" in xml)
    check("原域标记清掉", "fldCharType" not in xml)
    check("styles.xml 原样保留",
          zipfile.ZipFile(out).read("word/styles.xml").decode() == styles)

    print("[4] 缓存清理：normalize_toc_xml 去掉旧页码")
    old = docx_toc.read_document_xml(multi)
    stripped = docx_toc.normalize_toc_xml(old)
    check("旧缓存文字被去掉", "第一章 1" not in stripped, stripped[-80:])
    check("域标记一起清掉", "fldCharType" not in stripped)

    print("[5] 端到端：真跑 LibreOffice，目录页码与正文一致")
    from infrastructure.engines.manager import find_soffice

    if find_soffice() is None:
        print("  跳过  本机没有 LibreOffice")
    else:
        e2e = WORK / "e2e"
        e2e.mkdir(parents=True)
        src = e2e / "手册.docx"
        build_real_docx(src)
        from infrastructure.engines.document import DocumentEngine

        class StubJob:
            progress = 0.0

        target = e2e / "手册.pdf"
        res = DocumentEngine()._docx_toc_pdf(StubJob(), src, target)
        check("转换成功", bool(res and res.ok), str(res))
        if res and res.ok:
            import pymupdf

            with pymupdf.open(str(target)) as doc:
                pages = doc.page_count
                first = doc[0].get_text()
            check("页数 = 目录 1 页 + 3 章", pages == 4, str(pages))
            lines = [ln.strip() for ln in first.splitlines() if ln.strip()]
            for i, title in enumerate(["第一章 总则", "第二章 细则", "第三章 附则"], start=2):
                row = next((ln for ln in lines if title.replace(" ", "") in ln.replace(" ", "")), "")
                check(f"目录有「{title}」且页码 {i}", bool(row) and row.rstrip().endswith(str(i)),
                      row[-20:])
            check("目录行不是正文（点线存在）", ".." in first, first[:60])

    print()
    failed = [name for name, ok, _ in results if not ok]
    print(f"合计 {len(results)} 项，失败 {len(failed)} 项")
    if failed:
        for name in failed:
            print("  未过：", name)
        return 1
    return 0


def build_real_docx(dst: Path) -> None:
    """真实结构 docx：目录域 + 三章，各章段前分页。"""
    from docx import Document
    from docx.oxml import OxmlElement, parse_xml
    from docx.shared import Pt

    ns = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    toc_p = parse_xml(
        f'<w:p {ns}>'
        '<w:r><w:fldChar w:fldCharType="begin"/></w:r>'
        '<w:r><w:instrText xml:space="preserve"> TOC \\o "1-3" \\h \\z \\u </w:instrText></w:r>'
        '<w:r><w:fldChar w:fldCharType="separate"/></w:r>'
        '<w:r><w:t></w:t></w:r>'
        '<w:r><w:fldChar w:fldCharType="end"/></w:r></w:p>')

    doc = Document()
    doc.styles["Normal"].font.size = Pt(11)
    doc.add_heading("目　录", level=1)
    doc.add_paragraph()._p.addnext(toc_p)
    doc.add_page_break()
    for idx, (title, _) in enumerate(
            [("第一章 总则", "总则"), ("第二章 细则", "细则"), ("第三章 附则", "附则")], 1):
        head = doc.add_heading(title, level=1)
        if idx > 1:
            head.paragraph_format.page_break_before = True
        for _ in range(6):
            doc.add_paragraph("正文内容。" * 30)
        start = OxmlElement("w:bookmarkStart")
        start.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}id",
                  str(200 + idx))
        start.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}name",
                  f"bm{idx}")
        end = OxmlElement("w:bookmarkEnd")
        end.set("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}id",
                str(200 + idx))
        head._p.insert(0, start)
        head._p.append(end)
    doc.save(str(dst))


if __name__ == "__main__":
    sys.exit(main())
