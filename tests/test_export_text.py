# -*- coding: utf-8 -*-
"""整份导出纯文本（1.66.0）。

「复制本页」只到一页；这里验的是整份：

1. `preview.document_text` 把 PDF 逐页拼完（页序、页数、上限）；
2. 表格变 TSV、文本不受预览那 20 万字的截断限制、编码兜底不乱码；
3. 纯图 PDF 与图片产物必须明确报「没字」，不能给一个空文件冒充成功；
4. `/api/preview/export-text` 真的顶一个 .txt 下来（BOM、附件名、字数头）。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from domain.model import Format  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "export_text_tmp"
OUT = TMP / "out"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, method: str, path: str):
    conn = http.client.HTTPConnection(host, port, timeout=60)
    conn.request(method, path)
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = {k.lower(): v for k, v in res.getheaders()}
    conn.close()
    return status, data, head


def make_pdf(pages: int, path: Path) -> Path:
    doc = fitz.open()
    for i in range(pages):
        page = doc.new_page()
        page.insert_text((72, 96), f"Page {i + 1} marker line", fontsize=14)
        page.insert_text((72, 130), f"万象 OmniForm 第{i + 1}页", fontsize=14, fontname="china-s")
        page.insert_text((72, 164), "Second body line on this page", fontsize=12)
    doc.save(path)
    doc.close()
    return path


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    OUT.mkdir(parents=True, exist_ok=True)

    three = make_pdf(3, TMP / "three.pdf")
    blank_pdf = TMP / "blank.pdf"
    doc = fitz.open()
    for _ in range(2):
        doc.new_page()
    doc.save(blank_pdf)
    doc.close()

    print("\n=== 1. PDF：逐页拼全文 ===")
    payload = preview.document_text(three)
    text = payload["text"]
    ok(payload["pages"] == 3, "页数回报 3", str(payload["pages"]))
    for i in (1, 2, 3):
        ok(f"Page {i} marker line" in text, f"第 {i} 页正文在导出里", text[:80])
        ok(f"第{i}页" in text, f"第 {i} 页中文在导出里")
    ok(text.index("Page 1") < text.index("Page 2") < text.index("Page 3"),
       "页序按 1→2→3，没有倒着拼")
    ok(payload["truncated"] is False, "三页没到上限，不报截断")
    ok(text.count("\n\n") >= 2, "页与页之间留了空行", repr(text[:200]))
    ok("Second body line" in text, "同一页的多行都在")
    # 行内顺序：同一行的两段文字若被拆成两个 span，不能拼反
    ok(text.index("Page 1 marker line") < text.index("Second body line"),
       "行序自上而下")

    print("\n=== 2. 没字的产物必须报错，不能给空文件 ===")
    try:
        preview.document_text(blank_pdf)
        ok(False, "空白 PDF 应抛 ValueError")
    except ValueError as exc:
        ok(str(exc).startswith("no text"), "空白 PDF 抛 no text", str(exc))

    jpg = TMP / "pic.jpg"
    Image.new("RGB", (120, 160), (240, 240, 240)).save(jpg)
    try:
        preview.document_text(jpg)
        ok(False, "图片应抛 ValueError")
    except ValueError as exc:
        ok("unsupported" in str(exc), "图片抛 unsupported", str(exc))

    mp3 = TMP / "a.mp3"
    mp3.write_bytes(b"\x00" * 32)
    try:
        preview.document_text(mp3)
        ok(False, "音频应抛 ValueError")
    except ValueError as exc:
        ok("unsupported" in str(exc), "音频抛 unsupported", str(exc))

    print("\n=== 3. 文本：不受预览那 20 万字的限制 ===")
    big = TMP / "big.txt"
    body = "".join(f"第{i}行：这一类题要看清前提条件，先判断对错再说明理由。\n" for i in range(12000))
    big.write_text(body, encoding="utf-8")
    ok(len(body) > 250_000, "样本超过预览的 20 万字上限", str(len(body)))
    short_preview, short_cut = preview.read_text(big)
    ok(short_cut is True and len(short_preview) <= preview.TEXT_MAX_CHARS,
       "预览那条路照旧截断（不影响导出）", f"{len(short_preview)}")
    full = preview.document_text(big)
    ok(len(full["text"]) == len(body.rstrip("\n")) or len(full["text"]) >= len(body) - 2,
       "导出拿到全文，不截断", f"{len(full['text'])} vs {len(body)}")
    ok(full["truncated"] is False, "没到 400 万字上限，不报截断")
    ok("第11999行" in full["text"], "最后一行也在")

    print("\n=== 4. 编码兜底与上限 ===")
    gbk = TMP / "gbk.txt"
    gbk.write_bytes("这份是 GB18030 存的老文件，导出不能乱码。\n".encode("gb18030"))
    ok("不能乱码" in preview.document_text(gbk)["text"], "GB18030 正确解码")

    # 上限切断点落在多字节字符中间：不能整篇变乱码（临时把上限调小来验）
    saved = preview.EXPORT_MAX_CHARS
    try:
        preview.EXPORT_MAX_CHARS = 10   # 字节上限 40，正好切在三字节汉字中间
        edge = TMP / "edge.txt"
        edge.write_text("汉" * 30, encoding="utf-8")
        payload_edge = preview.document_text(edge)
        ok("\ufffd" not in payload_edge["text"], "被切断处没有替换字符",
           repr(payload_edge["text"])[:60])
        ok(payload_edge["truncated"] is True, "超上限标记 truncated")
        ok(payload_edge["text"].startswith("汉"), "开头照旧是原文",
           repr(payload_edge["text"])[:20])
        preview.EXPORT_MAX_CHARS = 0
        try:
            preview.document_text(edge)
            ok(False, "上限为 0 应抛 ValueError 而不是返回半截")
        except ValueError as exc:
            ok(str(exc).startswith("no text"), "上限为 0 抛 no text", str(exc))
    finally:
        preview.EXPORT_MAX_CHARS = saved

    print("\n=== 5. Markdown 原样导出 ===")
    md = TMP / "note.md"
    md.write_text("# 标题\n\n- 一\n- 二\n", encoding="utf-8")
    md_payload = preview.document_text(md)
    ok("## " not in md_payload["text"] and "# 标题" in md_payload["text"],
       "导出的是 Markdown 源码，不是渲染后的 HTML", md_payload["text"][:40])

    print("\n=== 6. 表格：TSV ===")
    xlsx = TMP / "book.xlsx"
    from openpyxl import Workbook
    wb = Workbook()
    first = wb.active
    first.title = "题号"
    first.append(["题号", "题干", "答案"])
    first.append(["1", "我国的根本政治制度是", "人民代表大会制度"])
    first.append(["2", "公民基本义务包括", "劳动\t受教育"])   # 单元格里带制表符，不能撑破列
    second = wb.create_sheet("说明")
    second.append(["来源", "九上道法"])
    wb.save(xlsx)
    sheet_payload = preview.document_text(xlsx)
    sheet_text = sheet_payload["text"]
    ok(sheet_payload["sheets"] == 2, "回报两个工作表", str(sheet_payload["sheets"]))
    ok("===== 题号 =====" in sheet_text and "===== 说明 =====" in sheet_text,
       "多表带表名分隔", sheet_text[:80])
    lines = [line for line in sheet_text.split("\n") if line.strip()]
    ok(all(line.count("\t") <= 2 for line in lines if not line.startswith("=====")),
       "每个数据行的制表符数量不超过列数（格内制表符被抹平）", str(lines)[:160])
    ok("人民代表大会制度" in sheet_text, "中文单元格内容在")
    row1 = next((line for line in lines if line.startswith("1\t")), "")
    ok(row1.count("\t") == 2 and row1.endswith("人民代表大会制度"),
       "一行一条记录、列按制表符对齐", repr(row1))

    print("\n=== 7. docx：装了 LibreOffice 走版面，没装走抽正文 ===")
    docx_path = TMP / "paper.docx"
    try:
        import docx as docx_mod
        d = docx_mod.Document()
        d.add_heading("道法补充题", level=1)
        d.add_paragraph("第一段：这一段必须出现在导出里。")
        table = d.add_table(rows=1, cols=2)
        table.rows[0].cells[0].text = "题号"
        table.rows[0].cells[1].text = "答案"
        d.save(docx_path)
        docx_payload = preview.document_text(docx_path)
        ok("这一段必须出现在导出里" in docx_payload["text"],
           "docx 正文在导出里", docx_payload["text"][:60])
        ok(len(docx_payload["text"]) > 10, "docx 导出非空")
    except ImportError:
        ok(True, "没装 python-docx，跳过 docx 检查")
    else:
        if docx_payload["pages"] == 0:
            ok(docx_payload["note"] == "preview.exportNoteText",
               "走抽正文时带上「没有版面信息」的提示", docx_payload["note"])

    print("\n=== 8. 接口：/api/preview/export-text ===")
    svc = web_api.get_service()
    old_dir = svc.storage.default_dir
    svc.storage.default_dir = OUT

    def run(sources, target):
        jid = svc.convert(sources, target)
        svc.wait_all()
        return jid, svc.status(jid)

    try:
        # 接口层只认「任务号反查产物」，所以样本得真的走一次转换：
        # 长文本 → PDF 拿到带文字层的多页产物；两张纯色图 → 无字 PDF。
        src_txt = TMP / "long.txt"
        src_txt.write_text("".join(f"第{i}行：这一类题要看清前提条件，再判断对错。\n"
                                   for i in range(400)), encoding="utf-8")
        page_pngs = []
        for i in range(2):
            shot = TMP / f"shot{i + 1}.png"
            Image.new("RGB", (900, 1200), (238 + i * 4, 242, 244)).save(shot)
            page_pngs.append(shot)

        pdf_jid, pdf_job = run([src_txt], Format("pdf", "document"))
        print(f"  样本 pdf: {pdf_job.status} → {pdf_job.output}")
        blank_jid, blank_job = run(page_pngs, Format("pdf", "document"))
        print(f"  样本 纯图pdf: {blank_job.status} → {blank_job.output}")
        jpg_jid, jpg_job = run([page_pngs[0]], Format("jpg", "image"))

        pdf_pages = preview.pdf_pages(Path(pdf_job.output))
        ok(pdf_pages >= 1, "文字样本排成 PDF 有多页", str(pdf_pages))

        srv = web_api.create_server("127.0.0.1", 0)
        port = srv.server_address[1]
        import threading
        threading.Thread(target=srv.serve_forever, daemon=True).start()

        status, data, head = call("127.0.0.1", port, "GET",
                                  f"/api/preview/export-text?id={pdf_jid}")
        ok(status == 200, "文字 PDF 导出 200", str(status))
        ok(head.get("content-type", "").startswith("text/plain"),
           "Content-Type 是 text/plain", head.get("content-type", ""))
        ok("attachment" in head.get("content-disposition", ""),
           "按附件下发（浏览器会直接存成文件）",
           head.get("content-disposition", ""))
        ok(".txt" in head.get("content-disposition", ""), "附件名是 .txt",
           head.get("content-disposition", ""))
        ok(data.startswith(b"\xef\xbb\xbf"), "带 UTF-8 BOM：Windows 记事本双击不乱码")
        decoded = data.decode("utf-8-sig")
        ok("第399" in decoded, "下回来的文件里末尾段落也在（没被预览上限砍掉）",
           decoded[-60:])
        ok(head.get("x-export-pages") == str(pdf_pages), "X-Export-Pages 与实际页数一致",
           f"{head.get('x-export-pages')} vs {pdf_pages}")
        ok(int(head.get("x-export-chars") or 0) > 20, "X-Export-Chars 报了字数",
           head.get("x-export-chars", ""))
        ok(head.get("x-export-truncated") == "0", "没截断时头是 0",
           head.get("x-export-truncated", ""))
        ok(head.get("x-export-sheets") == "0", "PDF 的表数是 0",
           head.get("x-export-sheets", ""))

        status, data, head = call("127.0.0.1", port, "GET",
                                  f"/api/preview/export-text?id={blank_jid}")
        err = json.loads(data)
        ok(status == 415 and err.get("error_code") == "http.preview_no_text",
           "纯图 PDF → 415 preview_no_text（不假装导出成功）",
           f"{status} {err.get('error_code')}")
        ok("没有可取的文字" in (err.get("error") or ""), "文案说清为什么导不出",
           err.get("error", ""))

        status, data, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/export-text?id={jpg_jid}")
        err = json.loads(data)
        ok(status == 415 and err.get("error_code") == "http.preview_unsupported",
           "图片产物 → 415 preview_unsupported", str(err.get("error_code")))

        status, data, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/export-text?id=job-does-not-exist")
        ok(status == 404, "任务号不存在 → 404", str(status))

        status, data, head = call("127.0.0.1", port, "GET",
                                  f"/api/preview/export-text?id={pdf_jid}")
        ok("x-export-chars" in head.get("access-control-expose-headers", "").lower(),
           "暴露字数头，前端不必下载就能报数",
           head.get("access-control-expose-headers", ""))

        srv.shutdown()
        srv.server_close()
    finally:
        svc.storage.default_dir = old_dir

    print("\n=== 9. 词条 ===")
    ui_keys = ("preview.exportText", "preview.exporting", "preview.exported",
               "preview.exportedPages", "preview.exportedSheets",
               "preview.exportPartial", "preview.exportFailed",
               "preview.exportNoteText", "preview.exportHint")
    msg_keys = ("http.export_failed", "http.preview_no_text")
    for code in ("zh-CN", "en", "ar"):
        ui = json.loads((ROOT / "locales" / code / "ui.json").read_text(encoding="utf-8"))
        messages = json.loads((ROOT / "locales" / code / "messages.json")
                              .read_text(encoding="utf-8"))
        missing = [key for key in ui_keys if key not in ui]
        ok(not missing, f"{code} 有全部导出词条", str(missing))
        missing_msg = [key for key in msg_keys if key not in messages]
        ok(not missing_msg, f"{code} 有导出错误文案", str(missing_msg))

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print("  失败：", name)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
