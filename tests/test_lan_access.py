# -*- coding: utf-8 -*-
"""手机访问的端到端行为：从局域网地址请求，验证配对与白名单。

为什么不用 127.0.0.1 测：服务端是按 `client_address` 区分本机/手机的，
只有真的连自己的局域网 IP，才走「非本机」分支。这台机器没有局域网地址时
这一段跳过并明说，不假装通过。
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from interfaces import lan  # noqa: E402
from interfaces import web_api  # noqa: E402

checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str) -> None:
    checks.append((bool(cond), name))


def call(port: int, method: str, path: str, body: bytes | None = None,
         headers: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def call_lan(ip: str, port: int, method: str, path: str, body: bytes | None = None,
             headers: dict | None = None):
    conn = http.client.HTTPConnection(ip, port, timeout=10)
    conn.request(method, path, body=body, headers=headers or {})
    res = conn.getresponse()
    data = res.read()
    status = res.status
    head = dict(res.getheaders())
    conn.close()
    return status, data, head


def main() -> int:
    # ---------- 本机监听：手机连不上 ----------
    local = web_api.create_server("127.0.0.1", 0)
    local_port = local.server_address[1]
    threading.Thread(target=local.serve_forever, daemon=True).start()
    status, body, _ = call(local_port, "GET", "/api/lan")
    view = json.loads(body)
    ok(status == 200, "本机可读 /api/lan")
    ok(view["active"] is False, "只绑本机时 active=false")
    ok(view["urls"] == [], "只绑本机时不给手机地址")
    ok(len(view["code"]) == 6 and view["code"].isdigit(), "口令是 6 位数字")
    ok(view["qr_available"] is True, "segno 就位，能出二维码")
    local.shutdown()
    local.server_close()

    # ---------- 绑 0.0.0.0：走手机分支 ----------
    ips = lan.lan_ipv4()
    if not ips:
        print("跳过：这台机器没有局域网 IPv4，无法模拟手机请求")
        return 0
    ip = ips[0]
    lan.set_enabled(True)
    srv = web_api.create_server("0.0.0.0", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        code = lan.code()
        ok(lan.bound_lan() is True, "绑 0.0.0.0 后 bound_lan()=true")

        status, body, _ = call_lan(ip, port, "GET", "/")
        ok(status == 200 and "配对" in body.decode("utf-8"), "手机打开首页看到配对页")
        ok("口令" in body.decode("utf-8"), "配对页提示去电脑上看口令")

        status, body, _ = call_lan(ip, port, "GET", "/api/targets?ext=pdf")
        ok(status == 401, "未配对请求接口被挡（401）")
        ok(b"lan_paired_only" in body, "401 带 lan_paired_only 码")

        status, body, _ = call_lan(ip, port, "GET", "/?t=000000")
        ok(status == 200 and "口令不对" in body.decode("utf-8"), "错口令回配对页并提示")

        status, body, head = call_lan(ip, port, "GET", f"/?t={code}")
        ok(status == 303, "对口令后 303 跳回首页")
        cookie = head.get("Set-Cookie", "")
        ok("omniform_lan=" in cookie, "配对成功种 cookie")
        ok("HttpOnly" in cookie and "SameSite=Lax" in cookie, "cookie 带 HttpOnly 与 SameSite")
        token = cookie.split("omniform_lan=")[1].split(";")[0]

        hdr = {"Cookie": f"omniform_lan={token}"}
        status, body, _ = call_lan(ip, port, "GET", "/api/targets?ext=pdf", headers=hdr)
        ok(status == 200, "配对后可查目标")
        ok(json.loads(body)["items"], "配对后拿到分组 items")

        status, body, _ = call_lan(ip, port, "GET", "/", headers=hdr)
        ok(status == 200 and b"<!DOCTYPE html>" in body, "配对后可打开首页")

        status, body, _ = call_lan(ip, port, "POST", "/api/lan",
                                   body=b'{"enabled": false}',
                                   headers={**hdr, "Content-Type": "application/json"})
        ok(status == 403, "手机侧不能改手机访问开关")
        ok(b"lan_scope" in body, "越权返回 lan_scope 码")

        status, body, _ = call_lan(ip, port, "POST", "/api/settings",
                                   body=b"{}",
                                   headers={**hdr, "Content-Type": "application/json"})
        ok(status == 403, "手机侧不能改设置")

        status, body, _ = call_lan(ip, port, "GET", "/api/share?id=nope", headers=hdr)
        ok(status == 404, "取件接口对不存在的任务回 404")

        # ---------- 手机侧真的跑一次转换：上传、看进度、取件、下载 ----------
        # 「手机能当操作端」不能只看接口放行：得真的传一个文件、跑完、再把产物拿回来。
        boundary = "----lanconvert" + uuid.uuid4().hex[:8]
        payload = b"".join([
            f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\nmd\r\n".encode(),
            (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
             f"filename=\"lan-demo.txt\"\r\nContent-Type: text/plain\r\n\r\n").encode()
            + "手机侧转换验证\n".encode() + b"\r\n",
            f"--{boundary}--\r\n".encode(),
        ])
        status, body, _ = call_lan(ip, port, "POST", "/api/convert", body=payload,
                                   headers={**hdr,
                                            "Content-Type":
                                                f"multipart/form-data; boundary={boundary}",
                                            "Content-Length": str(len(payload))})
        ok(status == 200, "手机侧能上传并发起转换")
        jid = json.loads(body).get("job_id", "") if status == 200 else ""
        state = ""
        for _ in range(40):
            status, body, _ = call_lan(ip, port, "GET", f"/api/job?id={jid}", headers=hdr)
            state = json.loads(body).get("status", "") if status == 200 else ""
            if state in ("done", "failed"):
                break
            time.sleep(0.4)
        ok(state == "done", "手机侧这一单真的跑完（done）")

        status, body, _ = call_lan(ip, port, "GET", f"/api/share?id={jid}", headers=hdr)
        share = json.loads(body) if status == 200 else {}
        ok(status == 200 and share.get("url", "").startswith(f"http://{ip}:{port}/api/download"),
           "手机侧能取件：给出可点开的下载地址")
        ok(str(share.get("qr", "")).startswith("data:image/png"), "取件二维码是真的 data URI")

        parts = urlsplit(share.get("url", ""))
        if parts.path:
            status, body, _ = call_lan(ip, port, "GET", f"{parts.path}?{parts.query}",
                                       headers=hdr)
            ok(status == 200 and "手机侧转换验证" in body.decode("utf-8", "replace"),
               "手机侧能下到产物内容")

            # 手机第一次扫码：手上还没有 cookie，只有口令。先换 cookie 再跟到下载页。
            status, body, head = call_lan(ip, port, "GET", f"{parts.path}?{parts.query}")
            ok(status == 303 and head.get("Location"), "未配对的扫码先 303 换 cookie")
            loc = head.get("Location", "")
            ok("t=" not in loc, "跳转地址里不再带一次性口令")
            fresh = head.get("Set-Cookie", "").split("omniform_lan=")[-1].split(";")[0]
            status, body, _ = call_lan(ip, port, "GET", loc,
                                       headers={"Cookie": f"omniform_lan={fresh}"})
            ok(status == 200 and "手机侧转换验证" in body.decode("utf-8", "replace"),
               "扫码跟随跳转后能下到产物")
        else:
            ok(False, "手机侧能下到产物内容")

        # 平均强度：连错 5 次后应被锁
        lan._state["sessions"].clear()
        for _ in range(5):
            call_lan(ip, port, "GET", "/?t=111111")
        status, body, _ = call_lan(ip, port, "GET", f"/?t={code}")
        ok(status == 200 and "次数过多" in body.decode("utf-8"), "连错 5 次后锁定，正确口令也先拦住")
    finally:
        srv.shutdown()
        srv.server_close()

    bad = [name for good, name in checks if not good]
    for good, name in checks:
        print(("  ✓ " if good else "  ✗ ") + name)
    print(f"\n共 {len(checks)} 项：通过 {len(checks) - len(bad)}，失败 {len(bad)}")
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
