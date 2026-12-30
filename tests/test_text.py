"""文本域端到端测试：Markdown / HTML / TXT 互转，以及经 LibreOffice 的 docx/pdf 路由。"""
from __future__ import annotations

import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import _suite_paths  # noqa: E402,F401  产物落 .runtime/temp/suite_out，不写用户目录

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402
from infrastructure.engines.manager import find_soffice  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "text_test"
passed = 0
failed = 0


def check(name: str, ok: bool, detail: str = "") -> None:
    global passed, failed
    if ok:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name}  {detail}")


def convert(svc, src: Path, ext: str):
    jid = svc.convert([src], Format(ext, DOCUMENT))
    svc.wait_all()
    job = svc.status(jid)
    return (job.status if job else "?"), (job.output if job else None), (
        job.error if job else "job missing")


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True)
    svc = build_service()
    svc.storage.set_default_dir(TMP / "out")

    md = TMP / "demo.md"
    md.write_text(
        "# 一级标题\n\n"
        "正文 **粗体** 与 [链接](https://example.com)。\n\n"
        "- 第一项\n- 第二项\n\n"
        "| 名称 | 数量 |\n| --- | --- |\n| 苹果 | 2 |\n\n"
        "```python\nprint('hi')\n```\n",
        encoding="utf-8",
    )
    html_src = TMP / "demo.html"
    html_src.write_text(
        "<!doctype html><html><head><title>T</title></head><body>"
        "<h2>二级标题</h2><p>段落 <b>加粗</b> <a href=\"https://example.com\">链接</a></p>"
        "<ul><li>甲</li><li>乙</li></ul>"
        "<table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2</td></tr></table>"
        "</body></html>",
        encoding="utf-8",
    )
    txt = TMP / "demo.txt"
    txt.write_text("第一段\n\n第二段\n", encoding="utf-8")

    print("\n=== 1. 探测与目标列表 ===")
    f = svc.detector.detect(md)
    check("Markdown 识别为文档", f.ext == "md" and f.category == DOCUMENT, str(f))
    check("HTML 识别", svc.detector.detect(html_src).ext == "html")
    check("TXT 识别", svc.detector.detect(txt).ext == "txt")
    targets = {t.ext for t in svc.targets_for(md)}
    check("Markdown 目标含 html/txt", {"html", "txt"} <= targets, str(targets))
    check("Markdown 可经路由到 pdf/docx", {"pdf", "docx"} <= targets, str(targets))
    html_targets = {t.ext for t in svc.targets_for(html_src)}
    check("HTML 目标含 md/txt", {"md", "txt"} <= html_targets, str(html_targets))
    txt_targets = {t.ext for t in svc.targets_for(txt)}
    check("TXT 目标含 md/docx", {"md", "docx"} <= txt_targets, str(txt_targets))

    print("\n=== 2. Markdown → HTML ===")
    status, out, err = convert(svc, md, "html")
    body = out.read_text(encoding="utf-8") if out else ""
    check("md → html 完成", status == "done" and bool(out), f"{status} {err}")
    check("HTML 含 h1", "<h1>一级标题</h1>" in body)
    check("HTML 含表格", "<table>" in body and "<th>名称</th>" in body)
    check("HTML 含围栏代码", "<pre><code class=\"language-python\">" in body)
    check("HTML 声明 UTF-8", 'charset="utf-8"' in body)

    print("\n=== 3. HTML → Markdown ===")
    status, out, err = convert(svc, html_src, "md")
    body = out.read_text(encoding="utf-8") if out else ""
    check("html → md 完成", status == "done" and bool(out), f"{status} {err}")
    check("Markdown 标题为 ATX", "## 二级标题" in body)
    check("Markdown 链接保留", "[链接](https://example.com)" in body)
    check("Markdown 列表保留", "- 甲" in body and "- 乙" in body)
    check("Markdown 表格保留", "| A | B |" in body and "| 1 | 2 |" in body)

    print("\n=== 4. HTML / Markdown → TXT ===")
    status, out, err = convert(svc, html_src, "txt")
    body = out.read_text(encoding="utf-8") if out else ""
    check("html → txt 完成", status == "done" and bool(out), f"{status} {err}")
    check("TXT 含正文", "二级标题" in body and "段落" in body and "加粗" in body)
    check("TXT 表格按制表符展开", "A\tB" in body)
    status, out, err = convert(svc, md, "txt")
    body = out.read_text(encoding="utf-8") if out else ""
    check("md → txt 完成", status == "done" and bool(out), f"{status} {err}")
    check("TXT 不含 Markdown 标题井号", "# 一级标题" not in body)

    print("\n=== 5. TXT → Markdown ===")
    status, out, err = convert(svc, txt, "md")
    body = out.read_text(encoding="utf-8") if out else ""
    check("txt → md 完成", status == "done" and bool(out), f"{status} {err}")
    check("正文原样保留", "第一段\n\n第二段" in body)

    print("\n=== 6. 经 LibreOffice 的 docx / pdf 路由 ===")
    if find_soffice() is None:
        print("  [跳过] 未找到 LibreOffice，跳过 docx/pdf 用例")
    else:
        status, out, err = convert(svc, md, "docx")
        check("md → html → docx 完成", status == "done" and bool(out), f"{status} {err}")
        if out:
            check("产物是有效 docx", zipfile.is_zipfile(out))
            from docx import Document
            doc = Document(str(out))
            texts = [p.text for p in doc.paragraphs if p.text]
            check("docx 保留标题文本", "一级标题" in texts, str(texts))
            check("docx 保留正文", any("正文" in t for t in texts), str(texts))
        status, out, err = convert(svc, html_src, "docx")
        check("html → docx 完成", status == "done" and bool(out), f"{status} {err}")
        status, out, err = convert(svc, md, "pdf")
        check("md → html → pdf 完成", status == "done" and bool(out), f"{status} {err}")
        if out:
            check("产物是 PDF", out.read_bytes()[:4] == b"%PDF")

    print(f"\n=== 结果：{passed} 通过，{failed} 失败 ===")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
