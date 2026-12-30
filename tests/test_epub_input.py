"""EPUB 输入验收：EPUB → HTML / Markdown / TXT / PDF / docx。

覆盖：
- 目标列表出现 html/md/txt/pdf/docx；
- 两章 spine 按顺序合并，标题、表格、图片、CSS 保留；
- 图片内联为 data URI，脚本被清理，跨章链接改成内部锚点；
- Markdown 不把 base64 图片塞进正文，TXT 保留章节文字；
- EPUB 经 HTML 交给 LibreOffice 可导出 PDF/docx；
- 损坏/缺 container 的 EPUB 给出中文原因，不残留半成品。
"""
from __future__ import annotations

import io
import shutil
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from _suite_paths import OUT  # noqa: E402  产物落 .runtime/temp/suite_out
from PIL import Image  # noqa: E402

from bootstrap import build_service  # noqa: E402
from domain.model import DOCUMENT, Format  # noqa: E402

TMP = ROOT / ".runtime" / "temp" / "test_epub_input"

PREFIX = "epubinput_test"
TMP.mkdir(parents=True, exist_ok=True)
OUT.mkdir(parents=True, exist_ok=True)

shutil.rmtree(TMP, ignore_errors=True)
TMP.mkdir(parents=True, exist_ok=True)
for p in OUT.glob(f"{PREFIX}*"):
    if p.is_dir():
        shutil.rmtree(p, ignore_errors=True)
    else:
        p.unlink(missing_ok=True)

passed = 0
failed = 0


def check(name: str, cond: bool, detail: str = "") -> None:
    global passed, failed
    if cond:
        passed += 1
        print(f"  [通过] {name}")
    else:
        failed += 1
        print(f"  [失败] {name} {detail}")


def run_convert(path: Path, target: str):
    jid = svc.convert([path], Format(target, DOCUMENT), preset={})
    svc.wait_all()
    return svc.status(jid)


def _docx_ok(path: Path) -> bool:
    try:
        from docx import Document
        doc = Document(str(path))
        return bool(doc.paragraphs or doc.tables)
    except Exception:
        return False


def make_epub(path: Path) -> None:
    """手写一个两章 EPUB：nav、NCX、CSS、PNG 图片和跨章链接都有。"""
    img = Image.new("RGB", (40, 30), "#0f6e56")
    pic = io.BytesIO()
    img.save(pic, format="PNG")
    pic_bytes = pic.getvalue()

    container = """<?xml version="1.0" encoding="utf-8"?>
<container version="1.0"
 xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="OEBPS/content.opf"
      media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""
    opf = """<?xml version="1.0" encoding="utf-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0"
         unique-identifier="bookid" xml:lang="zh-CN">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:identifier id="bookid">urn:uuid:epub-input-test</dc:identifier>
    <dc:title>测试电子书</dc:title>
    <dc:language>zh-CN</dc:language>
  </metadata>
  <manifest>
    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml"
          properties="nav"/>
    <item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>
    <item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>
    <item id="ch2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>
    <item id="css" href="styles/book.css" media-type="text/css"/>
    <item id="cover" href="images/cover.png" media-type="image/png"/>
  </manifest>
  <spine toc="ncx">
    <itemref idref="ch1"/>
    <itemref idref="ch2"/>
  </spine>
</package>
"""
    nav = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml"
      xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="zh-CN">
<head><title>目录</title></head>
<body><nav epub:type="toc"><ol>
<li><a href="text/ch1.xhtml">第一章</a></li>
<li><a href="text/ch2.xhtml">第二章</a></li>
</ol></nav></body></html>
"""
    ncx = """<?xml version="1.0" encoding="utf-8"?>
<ncx xmlns="http://www.daisy.org/z3986/2005/ncx/" version="2005-1">
<head><meta name="dtb:uid" content="urn:uuid:epub-input-test"/></head>
<docTitle><text>测试电子书</text></docTitle>
<navMap>
<navPoint id="n1" playOrder="1"><navLabel><text>第一章</text></navLabel>
<content src="text/ch1.xhtml"/></navPoint>
<navPoint id="n2" playOrder="2"><navLabel><text>第二章</text></navLabel>
<content src="text/ch2.xhtml"/></navPoint>
</navMap></ncx>
"""
    ch1 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">
<head><title>第一章</title>
<link rel="stylesheet" type="text/css" href="../styles/book.css"/>
<script>alert('xss');</script>
</head>
<body>
<h1>第一章 起点</h1>
<p>这是第一章正文。</p>
<img src="../images/cover.png" alt="封面"/>
<p><a href="ch2.xhtml#sec2">跳到第二章</a></p>
</body></html>
"""
    ch2 = """<?xml version="1.0" encoding="utf-8"?>
<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="zh-CN">
<head><title>第二章</title></head>
<body>
<h1 id="sec2">第二章 终点</h1>
<table><tr><th>姓名</th><th>数量</th></tr>
<tr><td>张三</td><td>3</td></tr></table>
</body></html>
"""
    css = "body { color: #123456; }\nh1 { border-bottom: 1px solid #ccc; }\n"

    with zipfile.ZipFile(path, "w") as zf:
        info = zipfile.ZipInfo("mimetype")
        info.compress_type = zipfile.ZIP_STORED
        zf.writestr(info, "application/epub+zip")
        for name, data in (
            ("META-INF/container.xml", container),
            ("OEBPS/content.opf", opf),
            ("OEBPS/nav.xhtml", nav),
            ("OEBPS/toc.ncx", ncx),
            ("OEBPS/text/ch1.xhtml", ch1),
            ("OEBPS/text/ch2.xhtml", ch2),
            ("OEBPS/styles/book.css", css),
        ):
            zf.writestr(name, data, zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/images/cover.png", pic_bytes, zipfile.ZIP_DEFLATED)


svc = build_service()
epub = TMP / f"{PREFIX}.epub"
make_epub(epub)

print("\n=== 1. 目标列表 ===")
targets = [t.ext for t in svc.targets_for(epub)]
for target in ("html", "md", "txt", "pdf", "docx"):
    check(f"EPUB 可转 {target}", target in targets, str(targets))

print("\n=== 2. EPUB → 单文件 HTML ===")
job = run_convert(epub, "html")
check("HTML 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
out = job.output if job else None
check("输出名为 .html", out is not None and out.suffix.lower() == ".html",
      str(out))
html = out.read_text(encoding="utf-8") if out and out.is_file() else ""
check("标题取 OPF", "测试电子书" in html, html[:120])
check("两章按 spine 顺序合并",
      html.index("第一章 起点") < html.index("第二章 终点"),
      str([html.index("第一章 起点"), html.index("第二章 终点")]))
check("表格保留", "姓名" in html and "张三" in html, html[:200])
check("图片内联为 data URI", "data:image/png;base64," in html, str(len(html)))
check("外部 CSS 已内联", "color: #123456" in html, html[:200])
check("脚本被清理", "alert('xss')" not in html and "<script" not in html,
      html[:200])
check("跨章链接改为内部锚点", 'href="#epub-ch-2#sec2"' in html, html[-300:])

print("\n=== 3. EPUB → Markdown / TXT ===")
job = run_convert(epub, "md")
check("Markdown 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
md = job.output.read_text(encoding="utf-8") if job and job.output and job.output.is_file() else ""
check("Markdown 含章节标题", "第一章 起点" in md and "第二章 终点" in md,
      md[:200])
check("Markdown 图片不塞 base64", "data:image" not in md and "封面" in md,
      md[:300])

job = run_convert(epub, "txt")
check("TXT 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
txt = job.output.read_text(encoding="utf-8") if job and job.output and job.output.is_file() else ""
check("TXT 保留章节文字", "第一章 起点" in txt and "第二章 终点" in txt,
      txt[:200])
check("TXT 不含 HTML 标签", "<h1" not in txt and "<table" not in txt, txt[:200])

print("\n=== 4. EPUB → PDF / docx（经 HTML + LibreOffice）===")
job = run_convert(epub, "pdf")
check("PDF 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
pdf_out = job.output if job else None
check("PDF 有 %PDF- 头",
      pdf_out is not None and pdf_out.is_file()
      and pdf_out.read_bytes()[:5] == b"%PDF-",
      str(pdf_out))

job = run_convert(epub, "docx")
check("docx 任务完成", job is not None and job.status == "done",
      f"{job.status if job else 'no job'} | {job.error if job else ''}")
docx_out = job.output if job else None
check("docx 可被 python-docx 打开",
      docx_out is not None and docx_out.is_file()
      and _docx_ok(docx_out), str(docx_out))

print("\n=== 5. 损坏 EPUB 的错误与清理 ===")
bad = TMP / f"{PREFIX}_bad.epub"
bad.write_bytes(b"not a zip")
job = run_convert(bad, "html")
check("损坏 EPUB 失败并给出中文原因",
      job is not None and job.status == "failed"
      and "EPUB" in (job.error or ""), str(job.error if job else ""))
check("失败不残留 HTML",
      not (OUT / f"{bad.stem}.html").exists(), str(OUT / f"{bad.stem}.html"))

missing = TMP / f"{PREFIX}_missing.epub"
with zipfile.ZipFile(missing, "w") as zf:
    zf.writestr("mimetype", "application/epub+zip")
job = run_convert(missing, "html")
check("缺 container 的 EPUB 失败并说明原因",
      job is not None and job.status == "failed"
      and "container.xml" in (job.error or ""), str(job.error if job else ""))

print(f"\n结果：{passed} 通过，{failed} 失败")
for p in OUT.glob(f"{PREFIX}*"):
    try:
        if p.is_dir():
            shutil.rmtree(p)
        else:
            p.unlink()
    except OSError:
        pass
shutil.rmtree(TMP, ignore_errors=True)
sys.exit(1 if failed else 0)
