# -*- coding: utf-8 -*-
"""上传途中连接断开（1.66.3 批次）：服务端不能崩、不能刷堆栈、不能留垃圾。

真实场景很常见：手机传一段视频，切到别的 App，浏览器把连接关了；或者桌面
点取消、F5 刷新。以前这条路径会把 ConnectionResetError 当成「上传数据坏了」，
回一句带 [WinError 10054] 的 400，紧接着写响应又抛一次，socketserver 打一整屏
traceback——日志被刷，用户看到的提示也没意义。

覆盖：
1. 上传到一半 RST 断开：服务端不打印 traceback。
2. 断开后服务还活着，接着能正常转换。
3. 断开的那个批次目录被清掉，不留半截文件。
4. 真的解析失败（不是断开）时，错误里只给异常类型，不给原始报文。
"""

from __future__ import annotations

import contextlib
import http.client
import io
import json
import os
import shutil
import socket
import struct
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from infrastructure.config import ConfigStore  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "upload_abort"
checks: list[tuple[bool, str]] = []


def ok(cond, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + str(detail)}")


def multipart(filename: str, content: bytes, target: str = "webp") -> tuple[bytes, str]:
    boundary = "----abort" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), boundary


def batches() -> list[Path]:
    root = Path(web_api.UPLOAD_ROOT)
    if not root.exists():
        return []
    return sorted(p for p in root.glob("batch-*") if p.is_dir())


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    (TMP / "out").mkdir(parents=True, exist_ok=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("output_dir", str(TMP / "out"))
    # 上传批次隔离到临时目录：不去动项目里真实的 .runtime/temp/uploads
    saved_upload_root = web_api.UPLOAD_ROOT
    web_api.UPLOAD_ROOT = TMP / "uploads"
    web_api.UPLOAD_ROOT.mkdir(parents=True, exist_ok=True)

    server = web_api.create_server("127.0.0.1", 0)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    before = {p.name for p in batches()}

    # 内存里的 stderr：socketserver 的 traceback 会写到这里
    captured = io.StringIO()
    real_stderr = sys.stderr
    try:
        print("\n=== 1. 上传到一半断开 ===")
        payload, boundary = multipart("abort.png", b"x" * 200000)
        head = (f"POST /api/convert HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\n"
                f"Content-Type: multipart/form-data; boundary={boundary}\r\n"
                f"Content-Length: {len(payload)}\r\n\r\n").encode()
        with contextlib.redirect_stderr(captured):
            sock = socket.create_connection(("127.0.0.1", port), timeout=10)
            sock.sendall(head + payload[:60000])          # 只发一小半就断
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
            sock.close()                                  # 直接 RST，模拟关页面
            time.sleep(2.5)
        err = captured.getvalue()
        if err:
            print("---- captured ----")
            print(err[:1800])
        ok("Traceback" not in err, "没有往 stderr 打堆栈",
           err.strip().splitlines()[-1] if err.strip() else "")
        ok("ConnectionResetError" not in err, "没有把 ConnectionResetError 抛到顶层",
           err.strip()[:120])

        print("\n=== 2. 服务还活着 ===")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            conn.request("GET", "/api/settings")
            resp = conn.getresponse()
            body = json.loads(resp.read().decode("utf-8"))
            ok(resp.status == 200 and isinstance(body, dict),
               "断开后 /api/settings 仍正常", f"{resp.status}")

            # 接着完整传一张图，确认转换链路没被刚才那次断开弄坏
            img = TMP / "after.png"
            Image.new("RGB", (40, 30), (12, 90, 200)).save(img)
            data, boundary2 = multipart("after.png", img.read_bytes())
            conn.request("POST", "/api/convert", body=data, headers={
                "Content-Type": f"multipart/form-data; boundary={boundary2}",
                "Content-Length": str(len(data)),
            })
            resp = conn.getresponse()
            out = json.loads(resp.read().decode("utf-8"))
            ok(resp.status == 200 and bool(out.get("job_id")),
               "断开之后还能正常提交任务", f"{resp.status} {out}")
            jid = out.get("job_id")
            deadline = time.time() + 60
            state = {}
            while jid and time.time() < deadline:
                conn.request("GET", f"/api/job?id={jid}")
                state = json.loads(conn.getresponse().read().decode("utf-8"))
                if state.get("status") in ("done", "failed"):
                    break
                time.sleep(0.1)
            ok(state.get("status") == "done", "这个任务跑完了", str(state.get("status")))
        finally:
            conn.close()

        print("\n=== 3. 半截批次已清理 ===")
        after = {p.name for p in batches()}
        new_left = sorted(after - before)
        # 中断那一批应该被删干净；正常完成的那一批也该被 DONE 订阅清掉
        ok(not new_left, "中断与完成任务都没留下批次目录", str(new_left))
        if new_left:
            for name in new_left:
                d = Path(web_api.UPLOAD_ROOT) / name
                print("   残留内容：", name, [p.name for p in d.iterdir()])

        print("\n=== 4. 解析失败只给异常类型 ===")
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
        try:
            bad = b"--nope\r\nContent-Disposition: form-data; name=\"file\"\r\n\r\nabc"
            conn.request("POST", "/api/convert", body=bad, headers={
                "Content-Type": "multipart/form-data; boundary=nope",
                "Content-Length": str(len(bad)),
            })
            resp = conn.getresponse()
            out = json.loads(resp.read().decode("utf-8"))
            detail = str((out.get("error_params") or {}).get("detail") or "")
            ok(resp.status in (400, 413), "坏上传返回 4xx", str(resp.status))
            ok("Error" in detail or detail == "", "detail 只是异常类型，不是原始报文", detail)
            ok("WinError" not in detail and "Traceback" not in detail,
               "detail 里没有 WinError / Traceback", detail)
        finally:
            conn.close()

        print("\n=== 5. 陈旧上传批次开机清理 ===")
        root = Path(web_api.UPLOAD_ROOT)
        old = root / "batch-olddead"
        old.mkdir(parents=True, exist_ok=True)
        (old / "left.png").write_bytes(b"x" * 4096)
        fresh = root / "batch-freshrun"
        fresh.mkdir(parents=True, exist_ok=True)
        (fresh / "in.png").write_bytes(b"x" * 4096)
        stale = time.time() - 2 * web_api.UPLOAD_SWEEP_AGE
        os.utime(old, (stale, stale))
        removed = web_api._sweep_stale_uploads()
        ok(not old.exists(), "超过一小时没动的批次被清掉", f"removed={removed}")
        ok(fresh.exists(), "刚开始的批次不会误删", "fresh 被删了")
        ok(removed == 1, "只删了该删的那一个", f"removed={removed}")
        # 非批次目录（比如用户自己放的东西）不在扫描范围
        other = root / "keep-me"
        other.mkdir(exist_ok=True)
        stale2 = time.time() - 3 * web_api.UPLOAD_SWEEP_AGE
        os.utime(other, (stale2, stale2))
        web_api._sweep_stale_uploads()
        ok(other.exists(), "只扫 batch-/fontcheck-，别的目录不动", "keep-me 被删了")
    finally:
        sys.stderr = real_stderr
        server.shutdown()
        server.server_close()
        web_api._config_store = saved
        web_api.UPLOAD_ROOT = saved_upload_root

    failed = [n for p, n in checks if not p]
    print(f"\n合计 {len(checks)} 项，失败 {len(failed)} 项")
    for n in failed:
        print("  失败：", n)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
