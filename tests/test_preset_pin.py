# -*- coding: utf-8 -*-
"""预设「固定到首页」（1.66.1）：首页快捷卡背后那一份数据。

覆盖：
1. 保存预设默认不钉；GET /api/presets 一定能读到布尔型 pinned。
2. /api/presets/pin 钉住、取消、重复钉都幂等。
3. 重存同名预设不传 pinned 时保留原来的钉状态（改参数不该被顺手摘下来），
   显式传 false 才取消。
4. 首页容量 6：第 7 个钉不上，回 http.pin_limit 且文案里有数字；
   腾出一个位子后能钉上。
5. 钉一个不存在的预设回 404 + http.preset_missing；坏 JSON 回 400。

配置落到 .runtime/preset_pin_tmp/config.json，不碰用户真实 data/config.json。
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

from infrastructure.config import ConfigStore  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import web_api  # noqa: E402

TMP = ROOT / ".runtime" / "preset_pin_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(port: int, path: str, body: dict | None = None, raw: bytes | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20)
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


def presets_by_name(port: int) -> dict:
    status, data = call(port, "/api/presets")
    return {p.get("name"): p for p in (data.get("presets") or [])}


def main() -> int:
    TMP.mkdir(parents=True, exist_ok=True)
    if (TMP / "config.json").exists():
        (TMP / "config.json").unlink()
    shutil.rmtree(TMP / "config.json", ignore_errors=True)

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")

    lan.set_enabled(True)
    srv = web_api.create_server("127.0.0.1", 0)
    lan.set_enabled(True)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        print("\n=== 1. 保存默认不钉，读数里带布尔 pinned ===")
        names = [f"快捷{i}" for i in range(1, 9)]
        for i, name in enumerate(names, 1):
            status, data = call(port, "/api/presets",
                                {"name": name, "target": "pdf" if i % 2 else "webp",
                                 "quality": 80, "profile": "compat"})
            ok(status == 200, f"存第 {i} 个预设 200", str(status))
        got = presets_by_name(port)
        ok(len(got) == len(names), "八个预设都在", str(len(got)))
        ok(all(p.get("pinned") is False for p in got.values()), "新存的预设默认没钉")
        ok(all(isinstance(p.get("pinned"), bool) for p in got.values()),
           "pinned 是布尔，不是 1/0", str([p.get("pinned") for p in got.values()][:3]))

        print("\n=== 2. 钉住 / 取消 / 重复钉 ===")
        status, data = call(port, "/api/presets/pin",
                            {"name": names[0], "pinned": True})
        ok(status == 200, "钉住 200", str(status))
        ok(data.get("pinned_max") == 6, "回里带着容量 6", str(data.get("pinned_max")))
        ok(presets_by_name(port)[names[0]]["pinned"] is True, "读回来是钉住的")

        status, data = call(port, "/api/presets/pin",
                            {"name": names[0], "pinned": True})
        ok(status == 200, "重复钉仍 200（幂等）", str(status))
        ok(sum(1 for p in (data.get("presets") or []) if p.get("pinned")) == 1,
           "重复钉没有变成两条钉住的")

        status, data = call(port, "/api/presets/pin",
                            {"name": names[0], "pinned": False})
        ok(status == 200 and presets_by_name(port)[names[0]]["pinned"] is False,
           "取消钉住生效", str(status))

        print("\n=== 3. 重存同名预设：不传 pinned 就保留 ===")
        call(port, "/api/presets/pin", {"name": names[0], "pinned": True})
        status, _ = call(port, "/api/presets",
                         {"name": names[0], "target": "pdf", "quality": 92,
                          "profile": "compact"})
        entry = presets_by_name(port)[names[0]]
        ok(status == 200, "重存 200", str(status))
        ok(entry["pinned"] is True, "改参数后仍然是钉住的（没被顺手摘掉）",
           str(entry.get("pinned")))
        ok(entry["quality"] == 92 and entry["profile"] == "compact",
           "参数确实改了", f"{entry['quality']}/{entry['profile']}")

        call(port, "/api/presets",
             {"name": names[0], "target": "pdf", "quality": 92,
              "profile": "compact", "pinned": False})
        ok(presets_by_name(port)[names[0]]["pinned"] is False,
           "显式传 false 才取消钉")

        print("\n=== 4. 首页容量 6 ===")
        for name in names[:6]:
            status, _ = call(port, "/api/presets/pin", {"name": name, "pinned": True})
            ok(status == 200, f"钉第 {names.index(name) + 1} 个 200", str(status))
        pinned = [n for n, p in presets_by_name(port).items() if p.get("pinned")]
        ok(len(pinned) == 6, "钉满 6 个", str(len(pinned)))

        status, data = call(port, "/api/presets/pin",
                            {"name": names[6], "pinned": True})
        ok(status == 400, "第 7 个钉不上（400）", str(status))
        ok(data.get("error_code") == "http.pin_limit", "错误码是 http.pin_limit",
           str(data.get("error_code")))
        ok("6" in str(data.get("error")), "文案里带着上限数字",
           str(data.get("error")))
        ok(presets_by_name(port)[names[6]]["pinned"] is False, "没被钉上")

        call(port, "/api/presets/pin", {"name": names[0], "pinned": False})
        status, _ = call(port, "/api/presets/pin", {"name": names[6], "pinned": True})
        ok(status == 200, "腾出一个位子后能钉上", str(status))

        print("\n=== 5. 异常输入 ===")
        status, data = call(port, "/api/presets/pin",
                            {"name": "不存在的预设", "pinned": True})
        ok(status == 404, "钉不存在的预设 404", str(status))
        ok(data.get("error_code") == "http.preset_missing", "错误码 http.preset_missing",
           str(data.get("error_code")))

        status, data = call(port, "/api/presets/pin", raw=b"{not json")
        ok(status == 400, "坏 JSON 400", str(status))
        ok(data.get("error_code") == "http.request_parse_failed", "错误码是解析失败",
           str(data.get("error_code")))

        status, data = call(port, "/api/presets/pin", {"pinned": True})
        ok(status == 404, "没给名字也按「找不到」处理", str(status))

        print("\n=== 6. 删掉已钉的预设 ===")
        call(port, "/api/presets/delete", {"name": names[6]})
        got = presets_by_name(port)
        ok(names[6] not in got, "删掉了就不在清单里")
        ok(sum(1 for p in got.values() if p.get("pinned")) == 5,
           "钉住的数量跟着少一个", str(sum(1 for p in got.values() if p.get("pinned"))))

        print("\n=== 7. 落盘 ===")
        raw = json.loads((TMP / "config.json").read_text(encoding="utf-8"))
        stored = {p["name"]: p.get("pinned") for p in raw.get("presets", [])}
        ok(stored.get(names[1]) is True, "钉的状态写进了配置文件",
           str(stored.get(names[1])))
        ok(names[6] not in stored, "删掉的预设不留在配置里")
    finally:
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
