# -*- coding: utf-8 -*-
"""刷新页面后把任务队列接回来（1.66.2）：GET /api/jobs。

覆盖：
1. 空队列：返回 jobs=[]、count=0（不让前端把「没有任务」误当成出错）。
2. 已结束的任务只在 recent 窗口内可见；recent=0 时一条都不给。
3. 已结束的条目最多 5 条（防止刷新一次刷出一面墙）。
4. 排队中 / 正在跑的任务一定出现，且带 filename、target、status、progress。
5. recent 传垃圾值不 400，回落到默认 600 秒。
6. 手机白名单里有 /api/jobs（手机切后台回来也要能接回队列）。

配置与产物落在 .runtime/restore_tmp，不碰用户真实 data/config.json。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import threading
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from infrastructure.config import ConfigStore  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "restore_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + str(detail)}")


def multipart(filename: str, content: bytes, target: str) -> tuple[bytes, str]:
    boundary = "----restore" + uuid.uuid4().hex
    parts = [
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"target\"\r\n\r\n{target}\r\n".encode(),
        f"--{boundary}\r\nContent-Disposition: form-data; name=\"quality\"\r\n\r\n85\r\n".encode(),
        (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; "
         f"filename=\"{filename}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode()
        + content + b"\r\n",
        f"--{boundary}--\r\n".encode(),
    ]
    return b"".join(parts), boundary


def get(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    raw = resp.read()
    return resp.status, json.loads(raw.decode("utf-8"))


def post(conn, path: str, body: bytes = b"", headers: dict | None = None):
    conn.request("POST", path, body=body, headers=headers or {})
    resp = conn.getresponse()
    raw = resp.read()
    return resp.status, json.loads(raw.decode("utf-8"))


def submit(conn, path: Path, target: str = "webp") -> str:
    body, boundary = multipart(path.name, path.read_bytes(), target)
    code, data = post(conn, "/api/convert", body, {
        "Content-Type": f"multipart/form-data; boundary={boundary}",
        "Content-Length": str(len(body)),
    })
    assert code == 200 and data.get("job_id"), (code, data)
    return data["job_id"]


def wait_done(conn, jid: str, timeout: float = 60.0) -> dict:
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        _, last = get(conn, f"/api/job?id={jid}")
        if last.get("status") in ("done", "failed", "canceled"):
            return last
        time.sleep(0.1)
    return last


def jobs_of(conn, query: str = "?recent=600") -> list[dict]:
    code, data = get(conn, f"/api/jobs{query}")
    assert code == 200, (code, data)
    return data.get("jobs") or []


def noisy(path: Path, size=(2200, 1700)) -> None:
    img = Image.effect_noise(size, 64).convert("RGB")
    img.save(path)


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("output_dir", str(TMP / "out"))
    (TMP / "out").mkdir(parents=True, exist_ok=True)
    lan.set_enabled(True)

    srv = web_api.create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    try:
        print("\n=== 1. 空队列 ===")
        code, data = get(conn, "/api/jobs")
        ok(code == 200, "空队列也是 200", str(code))
        ok(data.get("jobs") == [] and data.get("count") == 0,
           "空队列返回空数组与 0", str(data))

        print("\n=== 2. 结束的任务只在窗口里 ===")
        fast = TMP / "r0.png"
        Image.new("RGB", (64, 48), (30, 90, 60)).save(fast)
        ids = [submit(conn, fast) for _ in range(6)]
        states = [wait_done(conn, jid)["status"] for jid in ids]
        ok(all(s == "done" for s in states), "6 个小任务都完成", str(states))

        rows = jobs_of(conn, "?recent=600")
        ok(len(rows) == 5, "已结束的最多给 5 条", str(len(rows)))
        ok(all(r["status"] == "done" for r in rows), "这 5 条都是完成态",
           str([r["status"] for r in rows]))
        ok(all(r.get("filename") == "r0.png" for r in rows), "带上源文件名",
           str([r.get("filename") for r in rows]))
        ok(all(r.get("output") for r in rows), "完成态带产物名",
           str([r.get("output") for r in rows]))

        rows0 = jobs_of(conn, "?recent=0")
        ok(rows0 == [], "recent=0 时一条结束任务都不给", str(rows0))

        print("\n=== 3. 排队中的一定出现 ===")
        svc = web_api.get_service()
        svc.queue.set_files_workers(1)          # 逼出排队：一次只跑一个
        bigs = []
        for i in range(3):
            p = TMP / f"big{i + 1}.png"
            noisy(p)
            bigs.append(p)
        big_ids = [submit(conn, p) for p in bigs]
        rows = jobs_of(conn)
        mine = [r for r in rows if r.get("filename", "").startswith("big")]
        ok(len(mine) >= 1, "排队/在跑的任务出现在 /api/jobs", str(len(mine)))
        live = [r for r in mine if r["status"] in ("pending", "running")]
        ok(len(live) >= 1, "至少一条是 pending/running", str([r["status"] for r in mine]))
        sample = live[0] if live else mine[0]
        ok(sample.get("target") == "webp", "带目标格式", str(sample.get("target")))
        ok(isinstance(sample.get("progress"), (int, float)), "带数字进度",
           str(sample.get("progress")))
        ok(bool(sample.get("job_id")), "带任务号（前端要靠它取消/重试）",
           str(sample.get("job_id")))

        # 收尾：把还在跑的停掉，别让测试挂着
        for jid in big_ids:
            post(conn, f"/api/cancel?id={jid}")
        for jid in big_ids:
            wait_done(conn, jid, timeout=30)
        svc.queue.set_files_workers(6)

        print("\n=== 4. recent 传垃圾值 ===")
        code, data = get(conn, "/api/jobs?recent=abc")
        ok(code == 200, "非法 recent 不 400", str(code))
        ok(len(data.get("jobs") or []) == 5, "回落到默认窗口（仍是 5 条）",
           str(len(data.get("jobs") or [])))

        print("\n=== 5. 手机白名单 ===")
        ok("/api/jobs" in lan.MOBILE_GET, "手机上也能取队列快照",
           str(sorted(lan.MOBILE_GET))[:80])
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()
        web_api._config_store = saved

    failed = [n for passed, n in checks if not passed]
    print(f"\n合计 {len(checks)} 项，失败 {len(failed)} 项")
    for name in failed:
        print(f"  失败：{name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
