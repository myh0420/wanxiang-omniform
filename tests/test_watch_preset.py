"""监视项可以套预设（1.66.2）：参数跟着预设走，目标格式仍归监视项。

覆盖：
1. parse_item 收下 preset 名字、去掉首尾空格、超长截断到 40 字；没写就是空串。
2. watch_preset 名字 → 参数：不存在返回 ({}, False)；存在时带出 quality /
   profile / 高级参数（max_edge）/ 字体子集；quality 越界钳到 1..100。
3. 端到端：预设里写 max_edge=800、quality=35，监视「入 → webp」，丢一张
   1200×900 的 PNG，产物长边必须是 800 —— 证明参数真的进了转换。
4. 不套预设的条目：同样的图产物长边保持 1200，行为跟以前一模一样。
5. 预设中途被删：仍按默认参数转完（done 事件照出），同时记一条 error 事件
   message=preset_gone，产物长边回到 1200。

配置与产物都落在 .runtime/watch_preset_tmp，不碰用户真实 data/config.json。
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
from interfaces import (  # noqa: E402
    lan,
    web_api,
    web_watch,
)

TMP = ROOT / ".runtime" / "watch_preset_tmp"
checks: list[tuple[bool, str]] = []


def ok(cond: bool, name: str, detail: str = "") -> None:
    checks.append((bool(cond), name))
    print(f"  [{'通过' if cond else '失败'}] {name}{'' if cond else ' ' + detail}")


def call(port: int, path: str, body: dict | None = None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=60)
    if body is not None:
        conn.request("POST", path, body=json.dumps(body).encode(),
                     headers={"Content-Type": "application/json"})
    else:
        conn.request("GET", path)
    res = conn.getresponse()
    raw = res.read()
    conn.close()
    return res.status, json.loads(raw.decode("utf-8"))


def view(port: int) -> dict:
    return call(port, "/api/watch")[1]


def wait_kind(port: int, kind: str, *, count: int = 1,
              timeout: float = 40.0) -> dict:
    deadline = time.time() + timeout
    last: dict = {}
    while time.time() < deadline:
        last = view(port)
        if sum(1 for e in last.get("events", []) if e.get("kind") == kind) >= count:
            return last
        time.sleep(0.2)
    return last


def noisy_png(path: Path, size=(1200, 900)) -> None:
    """带点纹理的图：纯色图压出来的 webp 太小，测不出质量差异。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", size)
    px = img.load()
    for x in range(0, size[0], 4):
        for y in range(0, size[1], 4):
            v = (x * 7 + y * 13) % 255
            color = (v, (v * 3) % 255, (v * 5) % 255)
            for dx in range(4):
                for dy in range(4):
                    if x + dx < size[0] and y + dy < size[1]:
                        px[x + dx, y + dy] = color
    img.save(path)


def wait_dir(path: Path, pattern: str = "*.webp", timeout: float = 40.0,
             ready: bool = True) -> list[Path]:
    """等产物落盘（比数事件稳：重存监听项可能把事件清空）。

    ready=True 时还要等它「写完了」：文件刚出现的那一刻 Pillow 打不开，
    转换器还在往里写。
    """
    deadline = time.time() + timeout
    found: list[Path] = []
    while time.time() < deadline:
        found = sorted(path.glob(pattern)) if path.exists() else []
        if found:
            if not ready:
                return found
            try:
                with Image.open(found[0]) as im:
                    _ = im.size
                return found
            except Exception:
                found = []
        time.sleep(0.3)
    return found


def produced(snapshot: dict, kind: str = "done") -> list[Path]:
    out = []
    for event in snapshot.get("events", []):
        if event.get("kind") == kind and event.get("output"):
            out.append(Path(str(event["output"])))
    return out


def main() -> int:
    if TMP.exists():
        shutil.rmtree(TMP, ignore_errors=True)
    TMP.mkdir(parents=True, exist_ok=True)

    print("\n=== 0. 分类型规则的可视化编辑器（静态结构） ===")
    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "web" / "app.js").read_text(encoding="utf-8")
    css = (ROOT / "web" / "app.css").read_text(encoding="utf-8")
    ok('id="watchRulesRows"' in html, "规则行容器在页面里")
    ok('id="watchRulesAdd"' in html, "「加一条规则」按钮在页面里")
    ok('id="watchRules" type="hidden"' in html,
       "隐藏的 watchRules 还在（提交源不变，后端接口不用改）")
    ok("function makeTargetCombo" in js, "格式下拉抽成了通用一份")
    ok("makeTargetCombo(toEl, toggle, menu)" in js, "规则行也用它，不再各写一套")
    ok("document.body.appendChild(menu)" in js,
       "菜单打开时挂 body（否则被下面的行盖住）")
    ok("function watchRulesText" in js and "function addRuleRow" in js,
       "有行 → 文本的合成与加行函数")
    ok("const rules = watchRulesText();" in js,
       "提交时读的是行，不是那个隐藏框")
    ok(".rule-row" in css and ".rules-add" in css, "规则行有自己的样式")
    for lang in ("zh-CN", "en", "ar"):
        ui = json.loads((ROOT / "locales" / lang / "ui.json").read_text(encoding="utf-8"))
        missing = [k for k in ("watch.rulesFrom", "watch.rulesTo",
                               "watch.rulesAdd", "watch.rulesRemove") if not ui.get(k)]
        ok(not missing, f"{lang} 规则行四个词条都在", str(missing))

    inbox = TMP / "in"
    plain_inbox = TMP / "in_plain"
    gone_inbox = TMP / "in_gone"
    small_inbox = TMP / "in_small"
    max_inbox = TMP / "in_max"
    for folder in (inbox, plain_inbox, gone_inbox, small_inbox, max_inbox):
        folder.mkdir(parents=True, exist_ok=True)
    outbox = TMP / "out"

    saved = web_api._config_store
    web_api._config_store = ConfigStore(TMP / "config.json")
    web_api._config_store.set("watch", {"settle": 0.2, "interval": 0.2})
    web_api._config_store.set("presets", [{
        "name": "小图压 webp",
        "target": "webp",
        "quality": 35,
        "profile": "web",
        "options": '{"max_edge": 800}',
        "font_subset": "",
    }])

    lan.set_enabled(True)
    srv = web_api.create_server("127.0.0.1", 0)
    port = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        print("\n=== 1. 监听项里的 preset 字段 ===")
        item = web_watch.parse_item({"root": str(inbox), "target": "webp",
                                     "preset": "  小图压 webp  "})
        ok(item["preset"] == "小图压 webp", "收下预设名并去空格", item["preset"])
        item = web_watch.parse_item({"root": str(inbox), "target": "webp"})
        ok(item["preset"] == "", "没写预设就是空串", repr(item["preset"]))
        item = web_watch.parse_item({"root": str(inbox), "target": "webp",
                                     "preset": "x" * 60})
        ok(len(item["preset"]) == 40, "超长截断到 40 字", str(len(item["preset"])))

        print("\n=== 2. 预设名 → 参数 ===")
        preset, found = web_api.watch_preset("小图压 webp")
        ok(found is True, "存在的预设能取到", str(found))
        ok(preset.get("quality") == 35, "带出 quality", str(preset.get("quality")))
        ok(preset.get("profile") == "web", "带出 profile", str(preset.get("profile")))
        ok(preset.get("max_edge") == 800, "高级参数展开 max_edge", str(preset))
        ok("target_ext" not in preset, "不把目标格式塞进参数", str(sorted(preset)))
        preset, found = web_api.watch_preset("根本没有这个")
        ok(found is False and preset == {}, "不存在的预设 → ({}, False)", str(preset))

        web_api.get_config().set("presets", [
            {"name": "越界", "target": "webp", "quality": 500, "profile": "web"},
            {"name": "无质量", "target": "webp"},
            {"name": "字体", "target": "woff2", "font_subset": "4E00-9FFF"},
        ])
        preset, _ = web_api.watch_preset("越界")
        ok(preset.get("quality") == 100, "quality 500 钳到 100", str(preset))
        preset, _ = web_api.watch_preset("无质量")
        ok(preset.get("quality") == 85, "没写质量按 85", str(preset))
        ok(preset.get("profile") == "compat", "没写档位按 compat", str(preset))
        preset, _ = web_api.watch_preset("字体")
        ok(preset.get("font_subset") == "4E00-9FFF", "带出字体子集", str(preset))

        print("\n=== 2.5 内置参数档（新机器没存过预设也能选） ===")
        preset, found = web_api.watch_preset("builtin:small")
        ok(found is True and preset.get("quality") == 60,
           "内置「小体积」→ 质量 60", str(preset))
        preset, found = web_api.watch_preset("builtin:web")
        ok(found is True and preset.get("profile") == "web",
           "内置「网页用」带 web 档位", str(preset))
        preset, found = web_api.watch_preset("builtin:nope")
        ok(found is False and preset == {}, "不认识的内置档 → ({}, False)", str(preset))
        ok(web_api.watch_preset("  builtin:high  ")[1] is True,
           "内置档名前后空格要认得出")

        print("\n=== 3. 端到端：套预设真的生效 ===")
        web_api.get_config().set("presets", [{
            "name": "小图压 webp", "target": "webp", "quality": 35,
            "profile": "web", "options": '{"max_edge": 800}',
        }])
        status, data = call(port, "/api/watch/save", {"items": [
            {"root": str(inbox), "target": "webp", "preset": "小图压 webp",
             "output": str(outbox)},
            {"root": str(plain_inbox), "target": "webp", "output": str(outbox / "plain")},
            {"root": str(small_inbox), "target": "webp", "preset": "builtin:small",
             "output": str(outbox / "small")},
            {"root": str(max_inbox), "target": "webp", "preset": "builtin:lossless",
             "output": str(outbox / "max")},
        ], "auto_start": False})
        ok(status == 200, "四项保存成功", str(data)[:120])
        ok(len(data.get("items", [])) == 4, "四项都在", str(len(data.get("items", []))))
        ok(data["items"][0].get("preset") == "小图压 webp", "视图带回预设名",
           str(data["items"][0].get("preset")))
        ok(data["items"][1].get("preset") == "", "另一项没有预设",
           repr(data["items"][1].get("preset")))
        ok(data["items"][2].get("preset") == "builtin:small",
           "内置档名原样存回", repr(data["items"][2].get("preset")))

        call(port, "/api/watch/start", {})
        time.sleep(0.5)
        noisy_png(inbox / "big.png")
        files = wait_dir(outbox, "*.webp")
        ok(len(files) >= 1, "套预设的图转好了", str(files))
        if files:
            with Image.open(files[0]) as im:
                ok(max(im.size) == 800, "产物长边 800（预设生效）", str(im.size))
                ok(files[0].suffix.lower() == ".webp", "产物是 webp", files[0].suffix)

        noisy_png(plain_inbox / "big2.png")
        plain = wait_dir(outbox / "plain", "*.webp")
        ok(len(plain) >= 1, "不套预设的图也转好了", str(plain))
        if plain:
            with Image.open(plain[0]) as im:
                ok(max(im.size) == 1200, "没套预设时保持原尺寸（行为没变）", str(im.size))

        print("\n=== 3.5 内置档真影响产物：同一张图，小体积 vs 最高质量 ===")
        noisy_png(TMP / "same.png")
        for folder in (small_inbox, max_inbox):
            shutil.copy(TMP / "same.png", folder / "same.png")
        small = wait_dir(outbox / "small", "*.webp")
        big = wait_dir(outbox / "max", "*.webp")
        ok(bool(small) and bool(big), "两个内置档都转好了", f"{small} / {big}")
        if small and big:
            a, b = small[0].stat().st_size, big[0].stat().st_size
            ok(a < b * 0.9, "小体积档明显小于最高质量档", f"{a} vs {b} 字节")

        print("\n=== 4. 预设被删：照转，但要说话 ===")
        web_api.get_config().set("presets", [])
        preset, found = web_api.watch_preset("builtin:balanced")
        ok(found is True and preset.get("quality") == 80,
           "预设清空后内置档照样可选（不读配置）", str(preset))
        call(port, "/api/watch/save", {"items": [
            {"root": str(inbox), "target": "webp", "preset": "小图压 webp",
             "output": str(outbox)},
            {"root": str(plain_inbox), "target": "webp", "output": str(outbox / "plain")},
            {"root": str(gone_inbox), "target": "webp", "preset": "小图压 webp",
             "output": str(outbox / "gone")},
        ], "auto_start": False})
        noisy_png(gone_inbox / "third.png")
        gone = wait_dir(outbox / "gone", "*.webp")
        snap = view(port)
        ok(len(gone) >= 1, "预设丢了也照转", str(gone))
        if gone:
            with Image.open(gone[0]) as im:
                ok(max(im.size) == 1200, "退回默认参数（长边不缩放）", str(im.size))
        errs = [e for e in snap.get("events", [])
                if e.get("kind") == "error" and e.get("message") == "preset_gone"]
        ok(len(errs) >= 1, "记了一条 preset_gone 事件", str(len(errs)))
        ok(errs and errs[-1].get("source") == "third.png",
           "事件带上文件名", str(errs[-1].get("source") if errs else ""))
        ok(snap.get("running") is True, "监视没被打断", str(snap.get("running")))

        call(port, "/api/watch/stop", {})
        ok(view(port).get("running") is False, "能正常停下来")
    finally:
        srv.shutdown()
        srv.server_close()
        web_api._config_store = saved

    failed = [name for passed, name in checks if not passed]
    print(f"\n合计 {len(checks)} 项，失败 {len(failed)} 项")
    for name in failed:
        print(f"  失败：{name}")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
