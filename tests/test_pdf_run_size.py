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
    ok("_pdf_to_docx 内部调用归一函数", "self._normalize_pdf_docx(output)" in source)

    shutil.rmtree(TMP, ignore_errors=True)
    print(f"\n结果：{passed} 通过，0 失败")


if __name__ == "__main__":
    main()
