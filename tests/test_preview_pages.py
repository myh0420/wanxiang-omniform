# -*- coding: utf-8 -*-
"""存页面（页码范围）后端：/api/preview/pages。

以前一次只能存一页（「存本页」），发一份 40 页的标书给人看要点 40 下。
这里按「1-3,7」这样的写法渲染一段页码，打成一个 zip 回去。

覆盖：
1. `pages=1-2` 出一个 zip，里面两张 PNG，页号回在 X-Omni-Pages 头里。
2. 越界页被夹掉（要 1-3 中的 9），不报错、不多不少。
3. 写法认不出来（abc）→ 400 + 可读的提示词条。
4. 一次要的页数超过上限 → 400 too_many，而不是闷头渲染几十秒。
5. 手机白名单放行这条路由（不然手机上根本没这个按钮）。
"""

from __future__ import annotations

import http.client
import io
import json
import shutil
import sys
import threading
import time
import uuid
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402
import fitz  # noqa: E402

from infrastructure.config import ConfigStore  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preview_pages_test"
checks: list[tuple[bool, str]] = []


def ok(cond, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + str(detail)}")


def multipart(filename: str, content: bytes, target: str, extra: str = "") -> tuple[bytes, str]:
    boundary = "----pv" + uuid.uuid4().hex
    body = (
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode()
        + extra.encode()
        + (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
           f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n"
        + f"--{boundary}--\r\n".encode()
    )
    return body, boundary


def submit(conn, name: str, data: bytes, target: str) -> tuple[str, str]:
    """提交一次转换，返回 (job_id, 产物绝对路径)；失败给 ("", "")。"""
    body, boundary = multipart(name, data, target)
    conn.request("POST", "/api/convert", body=body, headers={
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    })
    resp = conn.getresponse()
    payload = json.loads(resp.read().decode("utf-8"))
    if resp.status != 200 or not payload.get("job_id"):
        raise RuntimeError(f"convert failed {resp.status} {payload}")
    jid = payload["job_id"]
    deadline = time.time() + 90
    while time.time() < deadline:
        conn.request("GET", f"/api/job?id={jid}")
        state = json.loads(conn.getresponse().read().decode("utf-8"))
        if state.get("status") in ("done", "failed"):
            if state["status"] != "done":
                return "", ""
            return jid, str(state.get("output_path") or "")
        time.sleep(0.1)
    return "", ""


def get(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp, resp.read()


def rewrite_pdf(path: Path, pages: int) -> None:
    """把已有 PDF 原地换成指定页数（先写临时文件再替换，避开 pymupdf 覆盖限制）。"""
    tmp = path.with_name(path.stem + ".tmp.pdf")
    if tmp.exists():
        tmp.unlink()
    doc = fitz.open()
    for _ in range(pages):
        page = doc.new_page(width=595, height=842)
        page.insert_text((72, 100), "page marker", fontsize=16)
    doc.save(str(tmp))
    doc.close()
    import os
    os.replace(tmp, path)


def main() -> int:
    shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    (TMP / "out").mkdir(parents=True, exist_ok=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("output_dir", str(TMP / "out"))

    server = web_api.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        print("\n=== 0. 准备一份 5 页 PDF ===")
        png = TMP / "seed.png"
        Image.new("RGB", (200, 260), (250, 250, 245)).save(png)
        jid, out_raw = submit(conn, "seed.png", png.read_bytes(), "pdf")
        if not jid:
            ok(False, "能先转出一个 PDF 产物")
            raise SystemExit(1)
        conn.request("GET", f"/api/preview/meta?id={jid}")
        meta = json.loads(conn.getresponse().read().decode("utf-8"))
        ok(meta.get("kind") == "pdf", "产物是 PDF", str(meta)[:120])
        out_pdf = Path(out_raw or "")
        if not out_pdf.is_absolute():
            out_pdf = (ROOT / out_pdf)
        out_pdf = out_pdf.resolve()
        if not out_pdf.exists():
            ok(False, "产物文件存在", str(out_pdf))
            raise SystemExit(1)
        # 换成 5 页的 PDF：路径不变（还是这个任务的产物），内容够测范围
        rewrite_pdf(out_pdf, 5)

        print("\n=== 1. 存 1-2 页 ===")
        resp, body = get(conn, f"/api/preview/pages?id={jid}&pages=1-2&w=800&fmt=png")
        ok(resp.status == 200, "返回 200", str(resp.status))
        ok(resp.getheader("Content-Type") == "application/zip", "是 zip",
           str(resp.getheader("Content-Type")))
        dispo = resp.getheader("Content-Disposition") or ""
        ok(".zip" in dispo and "filename*=UTF-8" in dispo, "文件名带 .zip 且编码正确", dispo)
        ok(resp.getheader("X-Omni-Pages") == "1,2", "页号头是 1,2",
           str(resp.getheader("X-Omni-Pages")))
        names: list[str] = []
        try:
            with zipfile.ZipFile(io.BytesIO(body)) as zf:
                names = zf.namelist()
                first = zf.read(names[0]) if names else b""
        except zipfile.BadZipFile as exc:
            ok(False, "能当 zip 打开", str(exc))
            names, first = [], b""
        ok(len(names) == 2, "包里有 2 张图", str(names))
        ok(first[:8] == b"\x89PNG\r\n\x1a\n", "第一张是真 PNG", str(first[:8]))
        ok(all("1" in n or "2" in n for n in names), "文件名里带页码", str(names))

        print("\n=== 2. 越界页被夹掉 ===")
        resp, body = get(conn, f"/api/preview/pages?id={jid}&pages=1-3,9&w=600&fmt=png")
        ok(resp.status == 200, "返回 200（不因为越界就报错）", str(resp.status))
        ok(resp.getheader("X-Omni-Pages") == "1,2,3", "只打包了 1,2,3",
           str(resp.getheader("X-Omni-Pages")))

        print("\n=== 3. 写法认不出来 ===")
        resp, body = get(conn, f"/api/preview/pages?id={jid}&pages=abc")
        payload = json.loads(body.decode("utf-8"))
        ok(resp.status == 400, "返回 400", str(resp.status))
        ok(payload.get("error_code") == "http.preview_pages_bad", "错误码对得上",
           str(payload.get("error_code")))
        ok("5" in str(payload.get("error")), "提示里说了共几页", str(payload.get("error"))[:80])

        print("\n=== 4. 超过一次上限 ===")
        # 把产物换成 80 页（路径不变），这样 1-80 就真的超上限
        rewrite_pdf(out_pdf, 80)
        wanted = web_api._parse_page_spec("1-80", 80)
        ok(len(wanted) == 80 and len(wanted) > web_api.PAGE_EXPORT_MAX,
           "1-80 解析出 80 页（上限 60）", str(len(wanted)))
        resp, body = get(conn, f"/api/preview/pages?id={jid}&pages=1-80")
        payload = json.loads(body.decode("utf-8"))
        ok(resp.status == 400, "80 页一次要，回 400", str(resp.status))
        ok(payload.get("error_code") == "http.preview_pages_too_many",
           "错误码是 too_many", str(payload.get("error_code")))
        # 分批就成：1-60 能过
        resp, body = get(conn, f"/api/preview/pages?id={jid}&pages=1-60&w=600")
        ok(resp.status == 200, "分批的 1-60 能打包", str(resp.status))
        ok(len((resp.getheader("X-Omni-Pages") or "").split(",")) == 60,
           "包里正好 60 页", str(resp.getheader("X-Omni-Pages"))[:40])

        print("\n=== 5. 手机白名单 ===")
        ok(lan.allow_method("/api/preview/pages", "GET"),
           "手机能访问 /api/preview/pages")
        ok(not lan.allow_method("/api/preview/pages", "POST"),
           "但只能 GET（存页面不改数据）")
    finally:
        conn.close()
        server.shutdown()
        server.server_close()
        web_api._config_store = saved

    failed = [n for p, n in checks if not p]
    print(f"\n合计 {len(checks)} 项，失败 {len(failed)} 项")
    for n in failed:
        print("  失败：", n)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
