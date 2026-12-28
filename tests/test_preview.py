# -*- coding: utf-8 -*-
"""产物在线预览的端到端行为（1.61.0）。

覆盖四件事：
1. 五种产物各自走对分支：PDF 按页渲染、图片原样直出、Markdown 渲染成安全 HTML、
   文本原样返回、不认识的格式明确拒绝。
2. 边界：页码越界、渲染宽度生效、任务号不存在、拿 name/path 伪造一律不认。
3. 手机访问白名单：没配对 401，配对后能看能翻，且 POST 侧不放宽。
4. 错误文案随 Accept-Language 变。

测试产物统一落到 .runtime/preview_tmp，不碰用户真实输出目录。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import fitz  # noqa: E402
from PIL import Image  # noqa: E402

from domain.model import Format  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import preview  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_tmp"
OUT = TMP / "out"

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(host: str, port: int, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None):
    conn = http.client.HTTPConnection(host, port, timeout=30)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def build_fixtures(svc) -> dict:
    """造样本产物：多页 PDF、Markdown、纯文本、图片、不支持预览的表格。"""
    TMP.mkdir(parents=True, exist_ok=True)
    if OUT.exists():
        shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir(parents=True, exist_ok=True)

    sheets = []
    for i in range(3):
        p = TMP / f"sheet{i + 1}.png"
        Image.new("RGB", (900, 1200), (240 + i, 244, 238)).save(p)
        sheets.append(p)

    txt = TMP / "note.txt"
    txt.write_text("预览测试正文\n第二行 <script>alert(1)</script>\n", encoding="utf-8")

    png = TMP / "photo.png"
    Image.new("RGB", (160, 120), (30, 120, 90)).save(png)

    csv = TMP / "table.csv"
    csv.write_text("姓名,分数\n张三,90\n", encoding="utf-8")
    jobs = {}

    def run(tag, sources, target):
        jid = svc.convert(sources, target)
        svc.wait_all()
        job = svc.status(jid)
        jobs[tag] = (jid, job)
        print(f"  样本 {tag}: {job.status} → {job.output}")
        return jid, job

    run("pdf", sheets, Format("pdf", "document"))
    run("md", [txt], Format("md", "document"))
    # 纯文本样本用 csv→tsv：产物 .tsv 属于文本类，且不需要额外引擎
    run("tsv", [csv], Format("tsv", "data"))
    run("jpg", [png], Format("jpg", "image"))
    run("xlsx", [csv], Format("xlsx", "data"))
    return jobs


def main() -> int:
    svc = web_api.get_service()
    old_dir = svc.storage.default_dir
    svc.storage.default_dir = OUT
    jobs = build_fixtures(svc)

    lan.set_enabled(True)
    srv = web_api.create_server("0.0.0.0", 0)
    lan.set_enabled(True)          # create_server 会按配置重置，必须放在它之后
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()

    try:
        pdf_jid, pdf_job = jobs["pdf"]
        md_jid, _ = jobs["md"]
        csv_jid, _ = jobs["tsv"]
        jpg_jid, _ = jobs["jpg"]
        xlsx_jid, _ = jobs["xlsx"]

        print("\n=== 1. PDF：meta 与按页渲染 ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={pdf_jid}")
        meta = json.loads(body)
        ok(status == 200 and meta.get("ok"), "meta 返回 200")
        ok(meta["kind"] == "pdf", "kind=pdf", str(meta))
        ok(meta["pages"] == 3, "页数 3（真多页 PDF）", str(meta.get("pages")))
        ok(meta["name"] == Path(pdf_job.output).name, "name 是产物文件名", meta.get("name"))
        ok(meta["size"] > 0, "size 有值")

        status, page1, head1 = call("127.0.0.1", port, "GET",
                                    f"/api/preview/page?id={pdf_jid}&page=1&w=1240")
        ok(status == 200, "第 1 页 200")
        ok(head1.get("Content-Type") == "image/jpeg", "第 1 页是 image/jpeg",
           str(head1.get("Content-Type")))
        ok(page1[:2] == b"\xff\xd8", "第 1 页是真 JPEG（FFD8）")
        ok(len(page1) > 8000, "第 1 页不是空图", f"{len(page1)} B")

        status, page3, _ = call("127.0.0.1", port, "GET",
                                f"/api/preview/page?id={pdf_jid}&page=3&w=1240")
        ok(status == 200 and page3 != page1, "第 3 页 200 且与第 1 页不同")

        status, small, _ = call("127.0.0.1", port, "GET",
                                f"/api/preview/page?id={pdf_jid}&page=1&w=480")
        ok(status == 200 and len(small) < len(page1), "w=480 的图确实比 w=1240 小",
           f"{len(small)} vs {len(page1)}")

        status, again, _ = call("127.0.0.1", port, "GET",
                                f"/api/preview/page?id={pdf_jid}&page=1&w=1240")
        ok(again == page1, "同一页重复请求字节一致（缓存不改变内容）")

        print("\n=== 2. 页码越界与错误本地化 ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/page?id={pdf_jid}&page=99")
        err = json.loads(body)
        ok(status == 400, "页码 99 → 400", str(status))
        ok(err.get("error_code") == "http.preview_page_range", "错误码是 http.preview_page_range",
           str(err.get("error_code")))
        ok("3" in (err.get("error") or ""), "错误文案带上总页数", str(err.get("error")))
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/page?id={pdf_jid}&page=0")
        ok(status == 400, "页码 0 → 400")

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/page?id={pdf_jid}&page=99",
                               headers={"Accept-Language": "en"})
        err_en = json.loads(body)
        ok(err_en.get("error_code") == "http.preview_page_range"
           and "pages" in (err_en.get("error") or "").lower(),
           "英文请求拿到英文文案", str(err_en.get("error")))

        print("\n=== 3. Markdown：渲染成安全 HTML ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={md_jid}")
        ok(json.loads(body)["kind"] == "markdown", "meta kind=markdown")
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={md_jid}")
        md = json.loads(body)
        ok(status == 200 and md.get("ok"), "文本接口 200")
        ok("预览测试正文" in md["text"], "原文照给（前端可切源码）")
        ok(md["html"].startswith("<p>") or "<p>" in md["html"], "有 HTML 渲染结果",
           md["html"][:60])
        ok("<script>" not in md["html"], "产物里的 script 没有被执行/透传")
        ok("&lt;script&gt;" in md["html"], "script 被转义成文本")

        print("\n=== 4. 纯文本与图片 ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={csv_jid}")
        ok(json.loads(body)["kind"] == "text", "tsv 当纯文本预览")
        status, body, _ = call("127.0.0.1", port, "GET", f"/api/preview?id={csv_jid}")
        plain = json.loads(body)
        ok("姓名" in plain["text"] and "张三" in plain["text"], "纯文本内容正确",
           plain["text"][:40])
        ok("html" not in plain, "纯文本不给 html 字段")

        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={jpg_jid}")
        jmeta = json.loads(body)
        ok(jmeta["kind"] == "image" and jmeta["pages"] == 1, "图片 kind=image, pages=1",
           str(jmeta))
        status, img, head = call("127.0.0.1", port, "GET",
                                 f"/api/preview/page?id={jpg_jid}")
        raw = Path(svc.status(jpg_jid).output).read_bytes()
        ok(status == 200 and img == raw, "图片按原字节直出（不解码重编码）")
        ok(head.get("Accept-Ranges") == "bytes", "图片响应带 Accept-Ranges")

        print("\n=== 5. 表格与不支持的格式 ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/meta?id={xlsx_jid}")
        xmeta = json.loads(body)
        ok(xmeta["kind"] == "sheet", "xlsx kind=sheet（表格能看）", str(xmeta))
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview/page?id={xlsx_jid}")
        ok(status == 415, "xlsx 页图 → 415（表格不排页面）", str(status))
        ok(json.loads(body).get("error_code") == "http.preview_unsupported",
           "错误码 http.preview_unsupported")
        status, body, _ = call("127.0.0.1", port, "GET",
                               f"/api/preview?id={xlsx_jid}")
        xdata = json.loads(body)
        ok(status == 200 and xdata.get("kind") == "sheet",
           "xlsx 文本接口给表格数据", str(status))

        print("\n=== 6. 伪造与越权 ===")
        status, body, _ = call("127.0.0.1", port, "GET",
                               "/api/preview/meta?id=job-does-not-exist")
        ok(status == 404, "不存在的任务号 → 404", str(status))
        status, body, _ = call("127.0.0.1", port, "GET",
                               "/api/preview/meta?name=..%2Fconfig.json")
        ok(status == 404, "只给 name 不认（必须任务号）", str(status))
        status, body, _ = call("127.0.0.1", port, "GET",
                               "/api/preview/page?name=src.png")
        ok(status == 404, "页图同样只认任务号")

        print("\n=== 7. 手机侧：未配对拦、配对后可用 ===")
        ips = lan.lan_ipv4()
        if not ips:
            print("  跳过：本机没有局域网 IPv4，无法模拟手机请求")
        else:
            ip = ips[0]
            lan.set_enabled(True)
            status, body, _ = call(ip, port, "GET",
                                   f"/api/preview/meta?id={pdf_jid}")
            ok(status == 401, "手机未配对 → 401", str(status))
            ok(json.loads(body).get("error_code") == "http.lan_paired_only",
               "错误码 http.lan_paired_only")

            code = lan.code()
            status, body, head = call(ip, port, "GET",
                                      f"/api/preview/meta?id={pdf_jid}&t={code}")
            token = ""
            for chunk in (head.get("Set-Cookie") or "").split(";"):
                if chunk.strip().startswith("omniform_lan="):
                    token = chunk.strip().split("=", 1)[1]
            ok(status in (200, 303), "扫码换 cookie 成功", str(status))
            ok(bool(token), "响应里带 session cookie")

            hdr = {"Cookie": f"omniform_lan={token}"}
            status, body, _ = call(ip, port, "GET",
                                   f"/api/preview/meta?id={pdf_jid}", headers=hdr)
            ok(status == 200 and json.loads(body)["kind"] == "pdf", "手机配对后能读 meta")
            status, img, _ = call(ip, port, "GET",
                                  f"/api/preview/page?id={pdf_jid}&page=2", headers=hdr)
            ok(status == 200 and img[:2] == b"\xff\xd8", "手机能翻到第 2 页")
            status, body, _ = call(ip, port, "GET", f"/api/preview?id={md_jid}", headers=hdr)
            ok(status == 200 and "html" in json.loads(body), "手机能看 Markdown 渲染")

            status, body, _ = call(ip, port, "POST", "/api/settings", body=b"{}",
                                   headers={**hdr, "Content-Type": "application/json",
                                            "Content-Length": "2"})
            ok(status in (403, 404, 405), "手机仍不能改设置（白名单没被放宽）", str(status))
    finally:
        srv.shutdown()
        srv.server_close()
        svc.storage.default_dir = old_dir

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print("  失败：", name)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
