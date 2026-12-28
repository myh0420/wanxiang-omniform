# -*- coding: utf-8 -*-
"""表格与演示文稿在线预览（1.63.0）。

覆盖：
1. xlsx 直读：meta kind=sheet，行列数据由 /api/preview 返回，值按人看得懂的样子
   （整数不带 .0、布尔 TRUE/FALSE、日期 ISO）。
2. 尾部空行、右侧空列被剪掉；全空的表老老实实返回空。
3. 大表截断：超过 300 行 / 40 列时明说截断，不把十万行塞给浏览器。
4. xls/ods 先转 xlsx；转不出来（没装 LibreOffice）时给空、接口 415 + 可本地化错误码。
5. pptx 走「排成页面」的 document 分支（真产物、真排版），页数与页图可用。
6. office_convert 的磁盘缓存对同一目标格式只留一份。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import threading
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from openpyxl import Workbook  # noqa: E402

from domain.model import Format  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_tmp"
OUT = TMP / "out_sheet"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None):
    conn = http.client.HTTPConnection(host, port, timeout=180)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def make_xlsx(path: Path, rows: list[list[object]], sheet: str = "成绩") -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = sheet
    for r in rows:
        ws.append(r)
    wb.save(str(path))
    wb.close()


def make_multi_sheet(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.title = "成绩"
    for r in [
        ["姓名", "分数", "及格", "日期", "备注", "   "],
        ["张三", 92, True, date(2026, 3, 5), "补考", "   "],
        ["李四", 59.5, False, datetime(2026, 3, 6, 14, 30), None, "   "],
        [],
        ["合计", 151.5],
    ]:
        ws.append(r)
    wb.create_sheet("空表")
    wb.save(str(path))
    wb.close()


def cache_files(ext: str) -> list[Path]:
    d = preview._office_cache_dir()
    return sorted(d.glob(f"*.{ext}")) if d.is_dir() else []


def main() -> int:
    svc = web_api.get_service()
    old_dir = svc.storage.default_dir
    svc.storage.default_dir = OUT
    TMP.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    print("=== 0. 造样本 ===")
    multi = OUT / "sheet-multi.xlsx"
    make_multi_sheet(multi)
    big = OUT / "sheet-big.xlsx"
    make_xlsx(big, [["序号", "值", "说明"]]
              + [[i, i * 1.5, f"第 {i} 行"] for i in range(1, 401)])
    wide = OUT / "sheet-wide.xlsx"
    make_xlsx(wide, [list(range(1, 46)), list(range(46, 91))])
    for p in (multi, big, wide):
        print(f"  {p.name}: {p.stat().st_size} 字节")

    # anchor：一个真产物任务（docx），后面借它的 output 挂上表格来验证接口链路——
    # 转换图里目前没有「→ xlsx」的路径，产物是 xlsx 的场景只能这样构造，但接口本身要通。
    md = TMP / "sheet-anchor.md"
    md.write_text("# 说明\n\n这张表用来验证表格预览接口。\n", encoding="utf-8")
    jid_anchor = svc.convert([md], Format("docx", "document"))

    # pptx：真产物（pdf → pptx 直连），验证「演示文稿也能翻页看」
    pdf_src = TMP / "slide-source.md"
    pdf_src.write_text(
        "# 第一页\n\n" + "这一页用来验证演示文稿预览。\n\n"
        "## 第二页\n\n" + "翻页、缩略图都应该照常工作。\n",
        encoding="utf-8",
    )
    jid_pdf = svc.convert([pdf_src], Format("pdf", "document"))
    svc.wait_all()
    pdf_job = svc.status(jid_pdf)
    jid_ppt = None
    if pdf_job.status == "done" and pdf_job.output:
        jid_ppt = svc.convert([Path(pdf_job.output)], Format("pptx", "document"))
    svc.wait_all()

    anchor = svc.status(jid_anchor)
    ppt = svc.status(jid_ppt) if jid_ppt else None
    print(f"  anchor docx: {anchor.status} → {anchor.output}")
    print(f"  pptx: {ppt.status if ppt else '未创建'} → {ppt.output if ppt else ''}")
    if anchor.status != "done":
        print("anchor 没造出来，接口断言没法做")
        svc.storage.default_dir = old_dir
        return 1

    lan.set_enabled(True)
    srv = web_api.create_server("0.0.0.0", 0)
    lan.set_enabled(True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    real_output = anchor.output
    try:
        print("\n=== 1. xlsx：meta 认成表格 ===")
        anchor.output = str(multi)
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview/meta?id={jid_anchor}")
        meta = json.loads(body)
        ok(status == 200 and meta.get("ok"), "meta 返回 200", f"{status} {meta}")
        ok(meta.get("kind") == "sheet", "kind=sheet（不排页面）", str(meta.get("kind")))
        ok(meta.get("ext") == "xlsx", "ext=xlsx", str(meta.get("ext")))
        ok(meta.get("pages") is None, "表格没有页数", str(meta.get("pages")))
        ok(meta.get("name") == "sheet-multi.xlsx", "文件名照原样", str(meta.get("name")))

        print("\n=== 2. 行列数据与取值形态 ===")
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={jid_anchor}")
        data = json.loads(body)
        ok(status == 200 and data.get("ok"), "/api/preview 返回 200", str(status))
        ok(data.get("kind") == "sheet", "kind=sheet", str(data.get("kind")))
        sheets = data.get("sheets") or []
        ok(len(sheets) == 2, "两个工作表都读到了", str(len(sheets)))
        ok(bool(sheets) and sheets[0]["name"] == "成绩", "表名保留",
           str(sheets[0]["name"] if sheets else ""))
        rows = sheets[0]["rows"] if sheets else []
        ok(len(rows) == 5, "中间的空行保留（表里有意留的空隙不能吞）", str(len(rows)))
        ok(bool(rows) and rows[3] == ["", "", "", "", ""], "第 4 行是空行",
           str(rows[3] if rows else ""))
        ok(bool(rows) and all(len(r) == 5 for r in rows),
           "右侧只有空格子的空列被剪掉（6 列 → 5 列）", str([len(r) for r in rows]))
        ok(bool(rows) and rows[1][1] == "92", "整数不带 .0", str(rows[1][1] if rows else ""))
        ok(bool(rows) and rows[2][1] == "59.5", "小数原样保留", str(rows[2][1] if rows else ""))
        ok(bool(rows) and rows[1][2] == "TRUE", "布尔显示 TRUE", str(rows[1][2] if rows else ""))
        ok(bool(rows) and rows[2][2] == "FALSE", "布尔显示 FALSE", str(rows[2][2] if rows else ""))
        ok(bool(rows) and rows[1][3] == "2026-03-05", "日期给 ISO", str(rows[1][3] if rows else ""))
        ok(bool(rows) and rows[2][3] == "2026-03-06 14:30:00", "带时间的给到秒",
           str(rows[2][3] if rows else ""))
        ok(bool(rows) and rows[2][4] == "", "空单元格是空字符串",
           repr(rows[2][4] if rows else ""))
        ok(len(sheets) == 2 and sheets[1]["rows"] == [], "空表返回空行列表",
           str(sheets[1]["rows"] if len(sheets) > 1 else ""))
        ok(data.get("truncated") is False, "小表不标截断", str(data.get("truncated")))

        print("\n=== 3. 大表与宽表：明说截断 ===")
        tail = OUT / "sheet-tail.xlsx"
        make_xlsx(tail, [["标题"], [], []])
        tsheets, _ = preview.read_sheet(tail)
        ok(len(tsheets) == 1 and tsheets[0]["rows"] == [["标题"]],
           "尾部空行被剪掉", str(tsheets[0]["rows"] if tsheets else ""))

        anchor.output = str(big)
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={jid_anchor}")
        bigd = json.loads(body)
        brows = bigd["sheets"][0]["rows"]
        ok(status == 200 and len(brows) == preview.MAX_SHEET_ROWS,
           f"只给前 {preview.MAX_SHEET_ROWS} 行", str(len(brows)))
        ok(bigd["sheets"][0]["rows_total"] == 401, "总行数如实报出",
           str(bigd["sheets"][0]["rows_total"]))
        ok(bigd["sheets"][0]["truncated"] is True, "标了截断",
           str(bigd["sheets"][0]["truncated"]))
        ok(bigd.get("truncated") is True, "顶层也标截断", str(bigd.get("truncated")))

        anchor.output = str(wide)
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={jid_anchor}")
        wided = json.loads(body)
        wrow = wided["sheets"][0]["rows"]
        ok(status == 200 and all(len(r) == preview.MAX_SHEET_COLS for r in wrow),
           f"只给前 {preview.MAX_SHEET_COLS} 列", str([len(r) for r in wrow]))
        ok(wided["sheets"][0]["cols_total"] == 45, "总列数如实报出",
           str(wided["sheets"][0]["cols_total"]))
        ok(wided["sheets"][0]["truncated"] is True, "宽表也标截断")

        print("\n=== 4. 老格式 xls/ods 先转 xlsx；转不出来要明说 ===")
        ok(preview.kind_of(multi.with_suffix(".xls")) == "sheet", "xls 认成表格")
        ok(preview.kind_of(multi.with_suffix(".ods")) == "sheet", "ods 认成表格")
        ok(".xlsx" in preview.SHEET_NATIVE and ".xls" not in preview.SHEET_NATIVE,
           "xls 不在直读集合里（要先转）")

        real_conv = preview.office_xlsx
        preview.office_xlsx = lambda p: (None, "preview.office_no_engine", "没有引擎")
        try:
            fake_ods = OUT / "fake.ods"
            fake_ods.write_bytes(b"not really a sheet")
            ok(preview.read_sheet(fake_ods) == ([], False),
               "转不出来时 read_sheet 返回空")
            anchor.output = str(fake_ods)
            status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={jid_anchor}")
            err = json.loads(body)
            ok(status == 415, "转不出来时接口 415", str(status))
            ok(err.get("error_code") == "http.preview_office_unavailable",
               "错误码 http.preview_office_unavailable", str(err.get("error_code")))
        finally:
            preview.office_xlsx = real_conv

        print("\n=== 5. pptx：真产物走 document 分支 ===")
        ok(preview.kind_of(Path("x.pptx")) == "document", "pptx 认成文档",
           preview.kind_of(Path("x.pptx")))
        ok(Path("x.pptx").suffix.lower() in preview.SLIDE_EXTS, "pptx 在 SLIDE_EXTS 里")
        if ppt is not None and ppt.status == "done" and ppt.output:
            status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview/meta?id={jid_ppt}")
            pmeta = json.loads(body)
            ok(status == 200 and pmeta.get("ok"), "pptx meta 200", f"{status} {pmeta}")
            ok(pmeta.get("kind") == "pdf", "kind=pdf（按页面看）", str(pmeta.get("kind")))
            ok(pmeta.get("ext") == "pptx", "ext=pptx", str(pmeta.get("ext")))
            ok(pmeta.get("layout") == "pages", "layout=pages", str(pmeta.get("layout")))
            ok((pmeta.get("pages") or 0) >= 1, "页数 ≥ 1", str(pmeta.get("pages")))
            status, page1, head = call("127.0.0.1", port, "GET",
                                       f"/api/preview/page?id={jid_ppt}&page=1&w=1240")
            ok(status == 200 and head.get("Content-Type") == "image/jpeg",
               "第 1 页是 JPEG", f"{status} {head.get('Content-Type')}")
            ok(page1[:2] == b"\xff\xd8", "第 1 页是真 JPEG")
        else:
            ok(False, "pptx 产物没造出来",
               ppt.error if ppt is not None else "jid 为空")

        print("\n=== 6. office_convert 的磁盘缓存 ===")
        cache_src = OUT / "cache-probe.docx"
        if not cache_src.is_file():
            from docx import Document

            doc = Document()
            doc.add_heading("缓存探针", level=1)
            doc.add_paragraph("这份 Word 只用来验证同一个目标格式只排一次。")
            doc.save(str(cache_src))
        before = len(cache_files("pdf"))
        first, code1, _ = preview.office_convert(cache_src, "pdf")
        mid = len(cache_files("pdf"))
        second, code2, _ = preview.office_convert(cache_src, "pdf")
        after = len(cache_files("pdf"))
        ok(first is not None, "第一次排出了 PDF", str(code1))
        ok(mid == before + 1, "第一次新增一份缓存", f"{before} → {mid}")
        ok(second == first, "第二次拿到同一份文件", f"{second} vs {first}")
        ok(after == mid, "第二次不再新增", f"{mid} → {after}")
        ok(preview._office_lock("k") is preview._office_lock("k"),
           "同一 key 拿同一把锁（单飞）")

        print("\n=== 7. 读不了的文件不乱报 ===")
        ok(preview.read_sheet(Path(__file__)) == ([], False), "源码文件当表格读 → 空")
        ok(preview.read_sheet(OUT / "nope.xlsx") == ([], False), "不存在的文件 → 空")
    finally:
        anchor.output = real_output
        srv.shutdown()
        svc.storage.default_dir = old_dir

    passed = sum(1 for c, _ in checks if c)
    print(f"\n共 {len(checks)} 项，通过 {passed}，失败 {len(checks) - passed}")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
