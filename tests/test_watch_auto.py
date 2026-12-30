# -*- coding: utf-8 -*-
"""监视项「跟随类型」（统一目标写 auto）：一个文件夹混放各类型也不用建多条规则。

背景：监视项目标一向要写死一个格式，同一个文件夹里图片和 pdf 混着放就得建两条
规则、还容易互相抢。规则表已经在 application/auto_dispatch.py 里（格式墙那颗胶囊
与命令行 `convert … auto` 同一份），这里把它接进监视：目标写 auto，每个文件按
自己的类型各挑默认目标；没有默认动作的类型（压缩包、字体）记一条 skip 并说明原因，
不能让文件悄悄留在原地以为转过了。

覆盖：
1. parse_item 接受 target=auto，规则值也能写 auto；auto 不算「未知格式」。
2. auto 与「既没目标也没规则」仍然互斥（写 auto 就算给了目标）。
3. 端到端：入目录丢一张 PNG + 一个 zip，自动启动后 PNG 转成 webp、zip 记 skip(no_auto_rule)。
4. 规则优先：png=auto、csv=json 混写时各走各的（auto 只作用于写了 auto 的那条）。
5. 不自动派发的类型不会被硬猜成别的格式。

配置与工作目录落在 .runtime/watch_auto_tmp，不碰用户真实 data/config.json。
"""

from __future__ import annotations

import http.client
import json
import shutil
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from PIL import Image  # noqa: E402

from infrastructure.config import ConfigStore  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import web_api  # noqa: E402
from interfaces import web_watch  # noqa: E402

TMP = ROOT / ".runtime" / "watch_auto_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(port: int, path: str, body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    if body is not None:
        conn.request("POST", path, body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json"})
    else:
        conn.request("GET", path)
    res = conn.getresponse()
    data = res.read()
    status = res.status
    conn.close()
    try:
        return status, json.loads(data.decode("utf-8"))
    except Exception:
        return status, {"raw": data[:200].decode("utf-8", "replace")}


def wait_events(port: int, *, timeout: float = 40.0) -> dict:
    """等到出现 done 且出现 skip，或者超时。"""
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = call(port, "/api/watch")[1]
        kinds = [e.get("kind") for e in last.get("events", [])]
        if "done" in kinds and "skip" in kinds:
            return last
        time.sleep(0.2)
    return last


def make_png(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), (20, 120, 90)).save(path)


def main() -> int:
    print("=== 1. 解析：auto 是动作，不是格式 ===")
    TMP.mkdir(parents=True, exist_ok=True)
    item = web_watch.parse_item({"root": str(TMP), "target": "AUTO"})
    ok(item["target"] == "auto", "target=AUTO 规整成 auto", item["target"])
    item = web_watch.parse_item(
        {"root": str(TMP), "rules": "png=auto, csv=json"})
    ok(item["rules"] == {"png": "auto", "csv": "json"},
       "规则值也能写 auto", str(item["rules"]))
    try:
        web_watch.parse_item({"root": str(TMP)})
        ok(False, "既没目标也没规则仍要报错")
    except web_watch.WatchError as exc:
        ok(exc.code == "http.watch_target_missing",
           "既没目标也没规则 → watch_target_missing", exc.code)
    ok(web_watch.AUTO_TARGET == "auto", "常量与界面/命令行一致")

    print("\n=== 2. 端到端：一个文件夹混放 png 与 zip ===")
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    inbox = TMP / "in"
    outbox = TMP / "out"
    inbox.mkdir(parents=True, exist_ok=True)
    outbox.mkdir(parents=True, exist_ok=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("watch", {"settle": 0.2, "interval": 0.2})
    lan.set_enabled(True)
    srv = web_api.create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    watcher = web_api.get_watch()
    try:
        status, data = call(port, "/api/watch/save", {"items": [
            {"root": str(inbox), "target": "auto", "output": str(outbox),
             "retries": 0},
        ]})
        ok(status == 200, "目标写 auto 能存下（不被当成未知格式）",
           f"{status} {data}")
        ok(data.get("items", [{}])[0].get("target") == "auto",
           "存回来的 target 还是 auto", str(data.get("items")))

        status, data = call(port, "/api/watch/start", {})
        ok(status == 200 and data.get("running") is True, "启动成功", str(status))

        # 监视线程的首轮 poll 会把「当前已有」的文件记成基线（include_existing
        # 默认关）。启动后要等它扫过一轮再放文件，否则新文件会被当成存量吞掉——
        # 这不是产品缺陷，是测试里的时序。
        time.sleep(1.5)
        make_png(inbox / "混放.png")
        (inbox / "资料.zip").write_bytes(b"PK\x05\x06" + b"\x00" * 18)
        snap = wait_events(port)
        events = snap.get("events", [])
        done = [e for e in events if e.get("kind") == "done"]
        skip = [e for e in events if e.get("kind") == "skip"]
        ok(len(done) == 1, "png 转成功一条", json.dumps(events, ensure_ascii=False))
        ok(done and str(done[0].get("output", "")).lower().endswith(".webp"),
           "按类型选了 webp（不是硬塞某个固定格式）",
           str(done[0].get("output")) if done else "")
        ok((outbox / "混放.webp").exists(), "产物落在指定输出目录")
        ok(len(skip) == 1, "zip 记一条 skip", json.dumps(skip, ensure_ascii=False))
        ok(skip and skip[0].get("message") == "no_auto_rule",
           "skip 原因是 no_auto_rule（界面有对应文案）",
           str(skip[0].get("message")) if skip else "")
        ok(skip and skip[0].get("source") == "资料.zip",
           "skip 事件带文件名", str(skip[0].get("source")) if skip else "")
        stats = snap.get("stats", {})
        ok(stats.get("processed") == 1 and stats.get("skipped") == 1,
           "统计：成功 1、跳过 1", str(stats))
        ok(not list(outbox.glob("*.zip")), "没有凭空造出一个 zip 产物")

        call(port, "/api/watch/stop", {})

        print("\n=== 3. 规则优先：只对写了 auto 的那类生效 ===")
        shutil.rmtree(outbox, ignore_errors=True)
        outbox.mkdir(parents=True, exist_ok=True)
        for f in inbox.iterdir():
            f.unlink()
        status, data = call(port, "/api/watch/save", {"items": [
            {"root": str(inbox), "target": "auto",
             "rules": "png=auto, csv=json", "output": str(outbox),
             "retries": 0},
        ]})
        ok(status == 200, "混写规则能存下", f"{status} {data}")
        call(port, "/api/watch/start", {})
        time.sleep(1.5)          # 同上：等首轮基线扫完再放文件
        make_png(inbox / "图.png")
        (inbox / "表.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        deadline = time.time() + 60
        # 不要靠事件计数判完成：事件是累加的，段 2 那条 done 会让「>=2」提前成立。
        # 直接看产物落没落盘。
        while time.time() < deadline:
            if len([p for p in outbox.iterdir() if p.is_file()]) >= 2:
                break
            time.sleep(0.3)
        outs = sorted(p.name for p in outbox.iterdir() if p.is_file())
        ok("图.webp" in outs, "png 走 auto → webp", str(outs))
        ok("表.json" in outs, "csv 走显式规则 → json（不被 auto 抢走）", str(outs))
        call(port, "/api/watch/stop", {})
    finally:
        try:
            watcher.stop()
        except Exception:
            pass
        srv.shutdown()
        web_api._config_store = saved

    print(f"\n合计 {len(checks)} 项，失败 {len([c for c in checks if not c[0]])} 项")
    failed = [name for good, name in checks if not good]
    if failed:
        print("  失败： " + "； ".join(failed))
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
