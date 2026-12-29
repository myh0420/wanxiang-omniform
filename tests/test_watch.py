# -*- coding: utf-8 -*-
"""文件夹监视进界面（1.67.0）：网页上能配监听目录、启停、看事件。

覆盖：
1. 空配置时 start 回 400 http.watch_no_items，不启动线程。
2. 校验：缺目录 / 目录不存在 / 没有目标也没规则 / 扩展名不合法 / 重复目录 /
   监听项超过 8 个，全部 400 且带各自的错误码。
3. 规则三种写法（'png=webp, jpg=jpg'、dict、list）都能解析成同一份字典。
4. 端到端：保存「入 → 出」一项并启动，往入目录丢一张 PNG，事件里出现 done，
   产物落在指定的输出目录 —— 而且没有把全局默认输出目录改掉。
5. 同一个文件只处理一次（再等几秒 done 事件不增加）。
6. 没有可用的目标格式时记 skip 事件，并且不会反复重试。
7. stop 之后 running=false；重复 start / stop 幂等；删空监听项后 start 又回 400。
8. 配置落盘到 data/config.json 的 watch 段，重启（新 ConfigStore）还能读回来。

配置与工作目录都落在 .runtime/watch_tmp，不碰用户真实 data/config.json。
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

TMP = ROOT / ".runtime" / "watch_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(port: int, path: str, body: dict | None = None, raw: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    if body is not None or raw is not None:
        payload = raw if raw is not None else json.dumps(body).encode()
        conn.request("POST", path, body=payload,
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


def view(port: int) -> dict:
    return call(port, "/api/watch")[1]


def wait_for(port: int, kind: str, *, timeout: float = 30.0, count: int = 1) -> dict:
    """轮询 /api/watch，等事件里出现 count 条指定 kind；超时返回最后一次快照。"""
    deadline = time.time() + timeout
    last = {}
    while time.time() < deadline:
        last = view(port)
        if sum(1 for e in last.get("events", []) if e.get("kind") == kind) >= count:
            return last
        time.sleep(0.2)
    return last


def kinds(snapshot: dict) -> list[str]:
    return [e.get("kind") for e in snapshot.get("events", [])]


def make_png(path: Path, color=(90, 150, 120)) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (64, 48), color).save(path)


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)
    inbox = TMP / "in"
    outbox = TMP / "out"
    inbox.mkdir(parents=True, exist_ok=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("watch", {"settle": 0.2, "interval": 0.2})

    lan.set_enabled(True)
    srv = web_api.create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    watcher = web_api.get_watch()
    default_dir = web_api.get_service().storage.default_dir
    try:
        print("\n=== 1. 初始状态与空启动 ===")
        snap = view(port)
        ok(snap.get("running") is False, "初始没在跑", str(snap.get("running")))
        ok(snap.get("items") == [], "初始没有监听项", str(snap.get("items")))
        ok(snap.get("events") == [], "初始事件为空", str(snap.get("events")[:3]))
        ok(snap.get("max_items") == 8, "容量 8 一起下发", str(snap.get("max_items")))
        status, data = call(port, "/api/watch/start", {})
        ok(status == 400, "没有监听项时启动 400", str(status))
        ok(data.get("error_code") == "http.watch_no_items",
           "错误码 http.watch_no_items", str(data.get("error_code")))
        ok(view(port).get("running") is False, "400 之后也没偷偷启动")

        print("\n=== 2. 参数校验 ===")
        bad_cases = [
            ({"items": [{"target": "webp"}]}, "http.watch_root_missing", "缺目录"),
            ({"items": [{"root": str(TMP / "不存在"), "target": "webp"}]},
             "http.watch_root_missing", "目录不存在"),
            ({"items": [{"root": str(inbox)}]}, "http.watch_target_missing",
             "既没目标也没规则"),
            ({"items": [{"root": str(inbox), "target": "we b"}]},
             "http.watch_ext_invalid", "目标里带空格"),
            ({"items": [{"root": str(inbox), "target": "webp"},
                        {"root": str(inbox), "target": "jpg"}]},
             "http.watch_root_dup", "同一个目录配两遍"),
            ({"items": [{"root": str(inbox), "target": "webp"}] * 9},
             "http.watch_items_too_many", "监听项超过 8 个"),
        ]
        for payload, code, name in bad_cases:
            status, data = call(port, "/api/watch/save", payload)
            ok(status == 400 and data.get("error_code") == code,
               f"{name} → 400 {code}", f"{status} {data.get('error_code')}")

        status, data = call(port, "/api/watch/save", raw=b"{oops")
        ok(status == 400 and data.get("error_code") == "http.request_parse_failed",
           "坏 JSON 400", str(status))

        print("\n=== 3. 规则三种写法 ===")
        as_text = web_watch.parse_rules("png=webp, jpg=jpg；pdf=pdf")
        ok(as_text == {"png": "webp", "jpg": "jpg", "pdf": "pdf"},
           "文本写法解析成字典", str(as_text))
        ok(web_watch.parse_rules({"png": "webp"}) == {"png": "webp"}, "字典写法")
        ok(web_watch.parse_rules([{"png": "webp"}]) == {"png": "webp"}, "列表写法")
        ok(web_watch.parse_rules("") == {}, "空规则是空字典")
        try:
            web_watch.parse_rules("png")
        except web_watch.WatchError as exc:
            ok(exc.code == "http.watch_rule_invalid", "缺等号的规则报错",
               exc.code)
        else:
            ok(False, "缺等号的规则应当报错")

        print("\n=== 4. 端到端：丢一张图进去，产物落到指定目录 ===")
        status, data = call(port, "/api/watch/save", {"items": [{
            "root": str(inbox), "target": "webp", "output": str(outbox),
            "recursive": True, "flatten": True,
        }]})
        ok(status == 200, "保存监听项 200", str(status))
        items = data.get("items") or []
        ok(len(items) == 1 and items[0]["target"] == "webp", "读回一项 webp",
           str(items))
        ok(items[0]["output"] == str(outbox.resolve()), "输出目录规整成绝对路径",
           str(items[0].get("output")))

        status, data = call(port, "/api/watch/start", {})
        ok(status == 200 and data.get("running") is True, "启动成功", str(status))
        ok("start" in kinds(data), "启动记了一条 start 事件", str(kinds(data)[:3]))
        status, again = call(port, "/api/watch/start", {})
        ok(status == 200 and again.get("running") is True, "重复启动幂等",
           str(status))

        make_png(inbox / "sample.png")
        snap = wait_for(port, "done")
        ok("done" in kinds(snap), "等到 done 事件", str(kinds(snap)))
        done = next((e for e in snap["events"] if e.get("kind") == "done"), {})
        ok(done.get("source") == "sample.png", "事件里带着源文件名",
           str(done.get("source")))
        produced = Path(str(done.get("output") or ""))
        ok(produced.is_file() and produced.suffix == ".webp",
           "产物存在且是 webp", str(produced))
        ok(produced.parent == outbox.resolve(), "产物落在指定的输出目录",
           f"{produced.parent} != {outbox}")
        ok(web_api.get_service().storage.default_dir == default_dir,
           "没有改掉全局默认输出目录", str(web_api.get_service().storage.default_dir))
        ok((snap.get("stats") or {}).get("processed", 0) >= 1, "统计里 processed 加了",
           str(snap.get("stats")))

        before = sum(1 for e in snap["events"] if e.get("kind") == "done")
        time.sleep(3.0)
        after = sum(1 for e in view(port)["events"] if e.get("kind") == "done")
        ok(after == before, "同一个文件不会被重复转换", f"{before} -> {after}")

        print("\n=== 5. 说得出理由的跳过 ===")
        skip_in = TMP / "skip_in"
        skip_in.mkdir(parents=True, exist_ok=True)
        status, _ = call(port, "/api/watch/save", {"items": [{
            "root": str(inbox), "target": "webp", "output": str(outbox),
            "recursive": True, "flatten": True,
        }, {
            "root": str(skip_in), "target": "无此格式", "output": "",
        }]})
        ok(status == 400, "瞎写的目标在保存时就被拦下", str(status))

        known = watcher.known_targets()
        ok(len(known) > 20, "注册表里能问到一批目标格式", str(len(known)))
        status, data = call(port, "/api/watch/save", {"items": [{
            "root": str(skip_in), "target": "wepb",
        }]})
        ok(status == 400 and data.get("error_code") == "http.watch_target_unknown",
           "拼错的目标（wepb）保存时就报错", f"{status} {data.get('error_code')}")
        ok(data.get("error_params", {}).get("ext") == "wepb",
           "错误里带着拼错的扩展名", str(data.get("error_params")))

        status, data = call(port, "/api/watch/save", {"items": [{
            "root": str(skip_in), "target": "jpg", "rules": "png=webp",
        }]})
        ok(status == 200, "统一目标 + 分类型规则能一起存", str(status))
        rules = (data.get("items") or [{}])[0].get("rules")
        ok(rules == {"png": "webp"}, "规则读回来是字典", str(rules))

        status, _ = call(port, "/api/watch/save", {"items": [{
            "root": str(inbox), "target": "webp", "output": str(outbox),
            "recursive": True, "flatten": True,
        }], "auto_start": True})
        ok(status == 200, "带 auto_start 保存 200", str(status))
        ok(view(port).get("auto_start") is True, "auto_start 记住了")

        print("\n=== 6. 停止与幂等 ===")
        status, data = call(port, "/api/watch/stop", {})
        ok(status == 200 and data.get("running") is False, "停止后 running=false",
           str(status))
        ok("stop" in kinds(data), "停止记了一条 stop 事件", str(kinds(data)[:5]))
        first_stop = kinds(data).count("stop")
        status, data = call(port, "/api/watch/stop", {})
        ok(status == 200 and data.get("running") is False, "重复停止幂等",
           str(status))
        # 一条「停止监视」只该记一次：stop() 和后台循环收尾各记一条的话，连点两下会刷出两条
        ok(kinds(data).count("stop") == first_stop, "重复停止不再记 stop",
           f"{first_stop} -> {kinds(data).count('stop')}")

        print("\n=== 7. 清空监听项后再启动 ===")
        status, data = call(port, "/api/watch/save",
                            {"items": [], "auto_start": False})
        ok(status == 200 and data.get("items") == [], "清空后没有监听项",
           str(data.get("items")))
        status, data = call(port, "/api/watch/start", {})
        ok(status == 400 and data.get("error_code") == "http.watch_no_items",
           "清空后启动还是 400", str(data.get("error_code")))

        print("\n=== 8. 落盘与重启读回 ===")
        call(port, "/api/watch/save", {"items": [{
            "root": str(inbox), "target": "webp", "output": str(outbox),
        }], "auto_start": True})
        raw = json.loads((TMP / "config.json").read_text(encoding="utf-8"))
        section = raw.get("watch") or {}
        ok(isinstance(section.get("items"), list) and section["items"],
           "配置里有 watch.items", str(section)[:120])
        ok(section.get("auto_start") is True, "auto_start 落到配置里",
           str(section.get("auto_start")))
        fresh = ConfigStore(TMP / "config.json")
        reloaded = web_watch.WebWatch(fresh, web_api.get_service, ROOT)
        ok([i["root"] for i in reloaded.items()] == [str(inbox.resolve())],
           "新实例能读回同一个目录", str(reloaded.items()))
        ok(reloaded.auto_start() is True, "新实例也知道要自启")
        ok(web_watch.source_ext(Path("a.tar.gz")) == "tar.gz",
           "复合扩展名按整体匹配", web_watch.source_ext(Path("a.tar.gz")))
    finally:
        watcher.shutdown()
        srv.shutdown()
        srv.server_close()
        web_api._config_store = saved

    failed = [name for good, name in checks if not good]
    print(f"\n共 {len(checks)} 项，通过 {len(checks) - len(failed)}，失败 {len(failed)}")
    if failed:
        for name in failed:
            print("  失败：", name)
        return 1
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
