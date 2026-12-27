"""PDF→docx 字号一致性（1.58.0）：同一句话内部不再出现 10pt / 10.5pt 交替。

问题现象（用户实测）：PDF 转出的 Word 里，某一句中几个字明显比周围大，
原 PDF 中这些字是同号的。根因不在 Word，而在 PDF：
1. PDF 里同一视觉行的正文常被拆成多个 span（字体子集不同、字重不同，或生成器
   把字号写成 10.5 / 10.48 这类抖动值）；
2. pdf2docx 按每个 span 各自 ``round(size*2)/2`` 量化字号再写 run，10.0 与 10.5
   就落成两档，肉眼可辨；
3. 为补 span 之间的水平空隙，pdf2docx 还会在这些 run 之间插 ``\\t``，
   中文正文里就多出莫名的宽空格。

修复：写盘后按段落做一次归一（``DocumentEngine._normalize_pdf_docx``）。
本测试覆盖：段内字号归一、制表符清理、大字号与上下标豁免、字符缩放清理、
幂等性，以及真实 PDF→docx 端到端。

跑法：python tests/test_pdf_run_size.py
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

TMP = ROOT / ".runtime" / "temp" / "runsize"
os.environ["OMNIFORM_HISTORY"] = str(TMP / "history.jsonl")

from docx import Document  # noqa: E402
from docx.oxml import OxmlElement  # noqa: E402
from docx.oxml.ns import qn  # noqa: E402
from docx.shared import Pt  # noqa: E402

from infrastructure.engines.document import DocumentEngine  # noqa: E402

passed = 0


def ok(name: str, cond: bool, detail: str = "") -> None:
    global passed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        print(f"  [失败] {name}{('：' + detail) if detail else ''}")
        raise SystemExit(1)


def runs_of(path: Path, index: int):
    return Document(str(path)).paragraphs[index].runs


def sz_of(run) -> float | None:
    return None if run.font.size is None else run.font.size.pt


def add_run(para, text: str, size: float | None):
    run = para.add_run(text)
    if size is not None:
        run.font.size = Pt(size)
    return run


def build_sample(path: Path) -> None:
    """手工搭一份「像 pdf2docx 输出」的 docx：段内字号抖动 + 中文之间的 tab。"""
    doc = Document()
    # 段落 0：正文，10pt 与 10.5pt 交替，中间夹一个补位 tab
    p = doc.add_paragraph()
    add_run(p, "1.我们要弘扬光荣传统、", 10)
    add_run(p, "\t", 10)
    add_run(p, "赓续红色血脉", 10.5)
    add_run(p, "，以实际行动把伟大建党精神继承下去。", 10)
    # 段落 1：标题，只有一种字号
    p = doc.add_paragraph()
    add_run(p, "三、伟大建党精神", 18)
    # 段落 2：拉丁文本里的 tab 必须保留
    p = doc.add_paragraph()
    add_run(p, "Name", 10)
    add_run(p, "\t", 10)
    add_run(p, "OmniForm", 10.5)
    # 段落 3：上标 run 不参与归一（脚注标记之类）
    p = doc.add_paragraph()
    add_run(p, "正文一句带脚注", 10)
    sup = add_run(p, "1", 10.5)
    sup.font.superscript = True
    # 段落 4：带 pdf2docx 的字符缩放（w:w）补偿
    p = doc.add_paragraph()
    add_run(p, "字号抖动的另一种形态", 10)
    scaled = add_run(p, "被缩放的一段", 10)
    rpr = scaled._element.get_or_add_rPr()
    w = OxmlElement("w:w")
    w.set(qn("w:val"), "104")
    rpr.append(w)
    doc.save(str(path))


def main() -> None:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    sample = TMP / "sample.docx"
    build_sample(sample)

    print("=== 1. 段内字号归一 ===")
    counts = DocumentEngine._normalize_pdf_docx(sample)
    para = runs_of(sample, 0)
    ok("正文段字号全部为 10pt", all(sz_of(r) == 10 for r in para),
       str([(r.text, sz_of(r)) for r in para]))
    ok("改造计数为写入（sizes>0）", counts["sizes"] > 0, str(counts))

    print("=== 2. 中文之间的补位制表符被删 ===")
    text = Document(str(sample)).paragraphs[0].text
    ok("段内没有制表符", "\t" not in text, repr(text))
    ok("汉字没有被误删", "赓续红色血脉" in text and "伟大建党精神" in text, repr(text))
    ok("tabs 计数为删除数", counts["tabs"] == 1, str(counts))

    print("=== 3. 大字号与上下标豁免 ===")
    ok("标题仍是 18pt", sz_of(runs_of(sample, 1)[0]) == 18,
       str([sz_of(r) for r in runs_of(sample, 1)]))
    sup_runs = runs_of(sample, 3)
    ok("上标 run 字号未被改写", sz_of(sup_runs[1]) == 10.5,
       str([(r.text, sz_of(r)) for r in sup_runs]))

    print("=== 4. 拉丁文本的 tab 保留、字号仍归一 ===")
    latin = runs_of(sample, 2)
    ok("拉丁 tab run 还在", any(r.text == "\t" for r in latin),
       str([(r.text, sz_of(r)) for r in latin]))
    latin_sizes = {sz_of(r) for r in latin if sz_of(r) is not None}
    ok("拉丁段字号也归一", len(latin_sizes) == 1, str(latin_sizes))

    print("=== 5. 字符缩放（w:w）被清掉 ===")
    scaled = runs_of(sample, 4)[1]
    rpr = scaled._element.rPr
    ok("w:w 已删除", rpr is None or rpr.find(qn("w:w")) is None)

    print("=== 6. 幂等：再跑一遍没有任何改动 ===")
    again = DocumentEngine._normalize_pdf_docx(sample)
    ok("第二次 sizes=0", again["sizes"] == 0, str(again))
    ok("第二次 tabs=0", again["tabs"] == 0, str(again))

    print("=== 7. 真实 PDF→docx 端到端 ===")
    try:
        import pymupdf as fitz
    except ImportError:                     # pragma: no cover - 环境缺 PyMuPDF 时跳过
        import fitz  # type: ignore
    pdf = TMP / "in.pdf"
    doc = fitz.open()
    page = doc.new_page(width=595, height=842)
    # 同一行里故意用两个字号，模拟 PDF 生成器把一行拆成多个 span 的效果
    page.insert_text((60, 100), "1.我们要弘扬光荣传统、", fontname="china-s", fontsize=10.0)
    page.insert_text((220, 100), "赓续红色血脉", fontname="china-s", fontsize=10.5)
    page.insert_text((290, 100), "，以实际行动继承下去。", fontname="china-s", fontsize=10.0)
    page.insert_text((60, 130), "2.学习红色文化，了解党的百年奋斗历史。",
                     fontname="china-s", fontsize=10.5)
    page.insert_text((60, 180), "三、伟大建党精神", fontname="china-s", fontsize=18.0)
    doc.save(str(pdf))
    doc.close()

    out = TMP / "out.docx"
    result = DocumentEngine()._pdf_to_docx(pdf, out)
    ok("转换成功", bool(result.ok), str(getattr(result, "detail", "")))
    body = [p for p in Document(str(out)).paragraphs if p.text.strip()]
    ok("正文段落存在", len(body) >= 3, f"段落数 {len(body)}")
    first = body[0]
    sizes = {sz_of(r) for r in first.runs if sz_of(r) is not None}
    ok("端到端：同一句话只有一个字号", len(sizes) == 1, str(sizes))
    ok("端到端：正文段没有制表符", "\t" not in first.text, repr(first.text))
    ok("端到端：正文句子完整",
       "我们要弘扬光荣传统" in first.text and "发扬" not in first.text,
       repr(first.text))

    print("=== 8. pdf→html 复用同一条管线（源码级确认） ===")
    source = (ROOT / "src" / "infrastructure" / "engines" / "document.py").read_text(
        encoding="utf-8"
    )
    ok("_pdf_html 内部调用 _pdf_to_docx", "self._pdf_to_docx(src, docx)" in source)
    ok("_pdf_to_docx 内部调用归一函数",
       "self._normalize_pdf_docx(output, src)" in source)

    print("=== 9. 列表编号抬齐、编号字体统一、编号后的空隙 ===")
    # 1.58.1：中文列表的「1.」「2.」在 PDF 里常比正文小半档到一档，pdf2docx 不会
    # 回正，编号与正文之间还会留一个补位制表符。
    listdoc = TMP / "list.docx"
    ld = Document()

    p = ld.add_paragraph()
    head = p.add_run("1.")
    head.font.size = Pt(9.0)
    body = p.add_run("我们要弘扬光荣传统、赓续红色血脉。")
    body.font.size = Pt(10.5)

    p = ld.add_paragraph()
    head = p.add_run("2.")
    head.font.size = Pt(8.0)
    body = p.add_run("学习红色文化，了解党的百年奋斗历史。")
    body.font.size = Pt(10.5)

    p = ld.add_paragraph()
    head = p.add_run("3.")
    head.font.size = Pt(6.0)
    body = p.add_run("走进红色文化教育基地。")
    body.font.size = Pt(10.5)

    p = ld.add_paragraph()
    head = p.add_run("a.")
    head.font.size = Pt(8.0)
    body = p.add_run("English item text.")
    body.font.size = Pt(10.5)

    p = ld.add_paragraph()
    head = p.add_run("4.")
    head.font.size = Pt(9.0)
    gap = p.add_run("\t")
    gap.font.size = Pt(9.0)
    body = p.add_run("参观革命旧址、纪念馆。")
    body.font.size = Pt(10.5)

    p = ld.add_paragraph()
    head = p.add_run("5.")
    head.font.size = Pt(10.5)
    head.font.name = "Times New Roman"
    hp = head._element.get_or_add_rPr()
    hp.find(qn("w:rFonts")).set(qn("w:eastAsia"), "Heiti")
    body = p.add_run("传承红色基因。")
    body.font.size = Pt(10.5)
    body.font.name = "Heiti"
    bp = body._element.get_or_add_rPr()
    bp.find(qn("w:rFonts")).set(qn("w:eastAsia"), "Heiti")

    p = ld.add_paragraph()
    mid = p.add_run("学习伟大建党精神\t弘扬光荣传统。")
    mid.font.size = Pt(10.5)

    p = ld.add_paragraph()
    latin = p.add_run("Name\tOmniForm")
    latin.font.size = Pt(10.5)

    ld.save(str(listdoc))
    DocumentEngine._normalize_pdf_docx(listdoc)
    lp = Document(str(listdoc)).paragraphs

    ok("9pt 编号抬到正文的 10.5pt",
       sz_of(lp[0].runs[0]) == 10.5, str([sz_of(r) for r in lp[0].runs]))
    ok("8pt 编号也抬齐（差 2.5pt 在容差内）",
       sz_of(lp[1].runs[0]) == 10.5, str([sz_of(r) for r in lp[1].runs]))
    ok("6pt 编号不动（差 4.5pt 超出容差）",
       sz_of(lp[2].runs[0]) == 6.0, str([sz_of(r) for r in lp[2].runs]))
    ok("英文列表编号不动",
       sz_of(lp[3].runs[0]) == 8.0, str([sz_of(r) for r in lp[3].runs]))
    ok("编号后的纯空白 run 被删", "\t" not in lp[4].text, repr(lp[4].text))
    ok("编号后的正文没被误删", "参观革命旧址" in lp[4].text, repr(lp[4].text))
    head_rf = lp[5].runs[0]._element.rPr.find(qn("w:rFonts"))
    ok("编号的西文字体统一为段内中文字体",
       head_rf.get(qn("w:ascii")) == "Heiti", str(dict(head_rf.attrib)))
    ok("run 内中文之间的制表符被剥掉",
       "\t" not in lp[6].text and "学习伟大建党精神" in lp[6].text,
       repr(lp[6].text))
    ok("拉丁文本的 run 内制表符保留", "\t" in lp[7].text, repr(lp[7].text))

    print("=== 10. 空字体名补齐（1.58.2） ===")
    # pdf2docx 解析不出子集字体名时会写 <w:rFonts w:ascii="" .../>，空串会覆盖
    # docDefaults 的主题字体，Word 里数字走西文、汉字走宋体，同字号也不同高。
    from infrastructure.engines.document import DocumentEngine as DE

    ok("子集前缀被剥掉并映射为宋体",
       DE._clean_font_name("ABCDEF+SimSun") == "宋体",
       DE._clean_font_name("ABCDEF+SimSun"))
    ok("逗号后缀被剥掉并映射为黑体",
       DE._clean_font_name("SimHei,Bold") == "黑体",
       DE._clean_font_name("SimHei,Bold"))
    ok("下划线后缀被剥掉并映射为楷体",
       DE._clean_font_name("KaiTi_GB2312") == "楷体",
       DE._clean_font_name("KaiTi_GB2312"))
    ok("厂商字体名不硬填（返回空串）",
       DE._clean_font_name("FZShuSong-Z01") == "",
       DE._clean_font_name("FZShuSong-Z01"))
    ok("西文字体名映射为 Times New Roman",
       DE._clean_font_name("TimesNewRoman,Bold") == "Times New Roman",
       DE._clean_font_name("TimesNewRoman,Bold"))

    fontdoc = TMP / "font.docx"
    fd = Document()
    p = fd.add_paragraph()
    blank = p.add_run("1.我们要弘扬光荣传统。")
    blank.font.size = Pt(9)
    rpr = blank._element.get_or_add_rPr()
    empty_rf = OxmlElement("w:rFonts")
    for attr in ("w:ascii", "w:hAnsi", "w:eastAsia"):
        empty_rf.set(qn(attr), "")
    rpr.insert(0, empty_rf)
    run2 = p.add_run("原有字体不动。")
    run2.font.size = Pt(9)
    run2.font.name = "Times New Roman"
    rpr2 = run2._element.get_or_add_rPr()
    rpr2.find(qn("w:rFonts")).set(qn("w:eastAsia"), "黑体")
    fd.save(str(fontdoc))

    fcounts = DocumentEngine._normalize_pdf_docx(fontdoc)
    ok("空字体名被补上（fonts>0）", fcounts["fonts"] > 0, str(fcounts))
    fp = Document(str(fontdoc)).paragraphs[0]
    rf_a = fp.runs[0]._element.rPr.find(qn("w:rFonts"))
    ok("ascii / hAnsi / eastAsia 都补成宋体",
       rf_a.get(qn("w:ascii")) == "宋体"
       and rf_a.get(qn("w:hAnsi")) == "宋体"
       and rf_a.get(qn("w:eastAsia")) == "宋体",
       str(dict(rf_a.attrib)))
    rf_b = fp.runs[1]._element.rPr.find(qn("w:rFonts"))
    ok("已有字体不被覆盖",
       rf_b.get(qn("w:ascii")) == "Times New Roman"
       and rf_b.get(qn("w:eastAsia")) == "黑体",
       str(dict(rf_b.attrib)))
    again_f = DocumentEngine._normalize_pdf_docx(fontdoc)
    ok("字体补齐是幂等的", again_f["fonts"] == 0, str(again_f))

    print("=== 11. PDF 主字体统计 ===")
    try:
        import pymupdf as fitz2
    except ImportError:                     # pragma: no cover
        import fitz as fitz2  # type: ignore
    fontpdf = TMP / "font.pdf"
    fd2 = fitz2.open()
    pg = fd2.new_page(width=595, height=842)
    pg.insert_text((60, 100), "我们要弘扬光荣传统，发扬光大。",
                   fontname="china-s", fontsize=10.5)
    pg.insert_text((60, 130), "2024 年 3 月 15 日", fontname="china-s", fontsize=10.5)
    fd2.save(str(fontpdf))
    fd2.close()
    cjk_font, latin_font = DE._pdf_main_fonts(fontpdf)
    ok("中文字体识别为黑体", cjk_font == "黑体", cjk_font)
    ok("数字用的也是中文字体", latin_font == "黑体", latin_font)
    miss = DE._pdf_main_fonts(TMP / "no-such.pdf")
    ok("读不到 PDF 时退回宋体", miss == ("宋体", "宋体"), str(miss))
    ok("_pdf_to_docx 把 PDF 路径传给归一函数",
       "self._normalize_pdf_docx(output, src)" in source)

    # 1.58.3：PDF 的 ToUnicode 把部分汉字写成「康熙部首 / CJK 部首补充」码位，
    # Word 按部首字形排版（字面更矮、基线上移），同一行里就「有字大、有字小」。
    print("=== 12. 部首码位还原 ===")
    ok("CJK 部首补充按表还原", DE._fix_pdf_text("\u2ea0族") == "民族",
       DE._fix_pdf_text("\u2ea0族"))
    ok("康熙部首按 NFKC 还原", DE._fix_pdf_text("改\u2fb0开放") == "改革开放",
       DE._fix_pdf_text("改\u2fb0开放"))
    ok("「一」「大」「人」这类高频部首字还原",
       DE._fix_pdf_text("\u2f24家\u2f00起来\u2f08民") == "大家一起来人民",
       DE._fix_pdf_text("\u2f24家\u2f00起来\u2f08民"))
    ok("正常文本一字不动", DE._fix_pdf_text("探究题：查阅资料") == "探究题：查阅资料")
    ok("全角标点不动（属于正常排版）",
       DE._fix_pdf_text("，（）：；？") == "，（）：；？",
       DE._fix_pdf_text("，（）：；？"))
    ok("表里没有的部首字符原样保留", DE._fix_pdf_text("\u2e82") == "\u2e82")
    ok("空串不炸", DE._fix_pdf_text("") == "")
    ok("还原是幂等的", DE._fix_pdf_text(DE._fix_pdf_text("\u2ea0族")) == "民族")

    raddoc = TMP / "radical.docx"
    dd = Document()
    p1 = dd.add_paragraph()
    add_run(p1, "改\u2fb0开放的\u2f24好局面，\u2ea0族复兴", 10.5)
    # 带制表符与手动换行的 run：改文本不能把 tab / br 一起抹掉
    p2 = dd.add_paragraph()
    add_run(p2, "1.", 10.5)
    p2.runs[-1]._element.append(OxmlElement("w:tab"))
    add_run(p2, "\u2ea0族", 10.5)
    dd.save(str(raddoc))
    rcounts = DE._normalize_pdf_docx(raddoc)
    ok("归一里带上了部首还原（radicals>0）", rcounts["radicals"] >= 2, str(rcounts))
    rd = Document(str(raddoc))
    ok("段落文本已还原", rd.paragraphs[0].text == "改革开放的大好局面，民族复兴",
       rd.paragraphs[0].text)
    kids = [c.tag.split("}")[1] for c in rd.paragraphs[1].runs[0]._element
            if c.tag.split("}")[1] != "rPr"]
    ok("还原文本时没动 run 里的 tab", "tab" in kids, str(kids))
    ok("带 tab 的段落文本也对", rd.paragraphs[1].text == "1.\t民族",
       repr(rd.paragraphs[1].text))
    ok("部首还原是幂等的", DE._normalize_pdf_docx(raddoc)["radicals"] == 0)

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n结果：{passed} 通过，0 失败")


if __name__ == "__main__":
    main()
