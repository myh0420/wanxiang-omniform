"""目标格式区的分组与悬停说明（1.58.4）：注册表 -> 接口 -> 前端，一条链钉住。

做这件事的起因：用户反馈「一点开 PDF，一百个按钮糊在一起，不知道点哪个」。
分组与说明都是展示层，但依据必须来自注册表——所以这里先验接口真的把
category 与 tool 带出来了，再验三语说明齐全，最后验前端确实按组渲染。
"""

from __future__ import annotations

import json
import re
import sys
import threading
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

LANGS = ("zh-CN", "en", "ar")

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def load_ui(lang: str) -> dict[str, str]:
    return json.loads((ROOT / "locales" / lang / "ui.json").read_text(encoding="utf-8"))


def fetch_targets(port: int, ext: str) -> dict:
    url = f"http://127.0.0.1:{port}/api/targets?ext={ext}&count=1"
    with urllib.request.urlopen(url, timeout=120) as res:
        return json.loads(res.read().decode("utf-8"))


def main() -> int:
    from interfaces import web_api

    server = web_api.create_server("127.0.0.1", 0)     # 端口 0：由系统挑一个空闲口
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        pdf = fetch_targets(port, "pdf")
        png = fetch_targets(port, "png")
        others = {ext: fetch_targets(port, ext)
                  for ext in ("mp4", "xlsx", "tar", "srt", "ttf")}
    finally:
        server.shutdown()
        server.server_close()

    items = pdf.get("items") or []
    check("接口返回结构化 items", bool(items), len(items))
    check("items 与 targets 是同一批目标",
          {str(i["ext"]) for i in items} == set(pdf.get("targets") or []),
          len(items))
    check("每项都带 category 与 tool",
          all(i.get("category") and isinstance(i.get("tool"), bool) for i in items),
          [i for i in items if not i.get("category")][:3])
    check("tool 标记与扩展名形状一致（扩展名不含连字符）",
          all(i["tool"] == ("-" in str(i["ext"])) for i in items),
          [i for i in items if i["tool"] != ("-" in str(i["ext"]))][:3])

    by_ext = {str(i["ext"]): i for i in items}
    check("PDF 源里「转 Word」是格式、不是工具",
          by_ext.get("docx", {}).get("tool") is False, by_ext.get("docx"))
    check("pdf-merge 被标成工具", by_ext.get("pdf-merge", {}).get("tool") is True,
          by_ext.get("pdf-merge"))
    check("PDF 源同时有格式与工具两类",
          any(i["tool"] for i in items) and any(not i["tool"] for i in items),
          len(items))

    png_exts = {str(i["ext"]) for i in png.get("items") or []}
    check("图片源里带图片类目标", "jpg" in png_exts and "webp" in png_exts, sorted(png_exts)[:6])

    ui = {lang: load_ui(lang) for lang in LANGS}
    tip_keys = {lang: {k for k in ui[lang] if k.startswith("ui.tip.")} for lang in LANGS}
    check("三语 ui.tip.* 数量一致",
          len({len(v) for v in tip_keys.values()}) == 1,
          {lang: len(v) for lang, v in tip_keys.items()})

    tools = {str(i["ext"]) for i in items if i["tool"]}
    missing = sorted(t for t in tools if f"ui.tip.{t}" not in ui["zh-CN"])
    check("PDF 源的每个工具都有说明", not missing, missing[:8])

    all_tools = {str(i["ext"]) for i in items if i["tool"]}
    all_tools |= {str(i["ext"]) for i in png.get("items") or [] if i["tool"]}
    for data in others.values():
        all_tools |= {str(i["ext"]) for i in data.get("items") or [] if i["tool"]}
    check("多源合计覆盖全部工具", len(all_tools) >= 80, len(all_tools))

    hint_cats = {k.split(".", 2)[2] for k in ui["zh-CN"] if k.startswith("ui.catHint.")}
    cats = {str(i["category"]) for i in items} | {str(i["category"]) for i in png.get("items") or []}
    check("出现的每个域都有兜底说明", cats <= hint_cats, sorted(cats - hint_cats))

    for key in ("ui.group.common", "ui.group.other", "ui.targets.expand",
                "ui.targets.collapse", "cat.subtitle", "cat.font"):
        check(f"三语都有 {key}", all(key in ui[lang] and ui[lang][key] for lang in LANGS))
    check("展开文案带 {count} 占位", "{count}" in ui["zh-CN"]["ui.targets.expand"],
          ui["zh-CN"]["ui.targets.expand"])

    app = (ROOT / "web" / "app.js").read_text(encoding="utf-8", errors="replace")
    check("前端有分组函数", "function groupTargets(" in app)
    check("前端分组键来自后端 category", "item.category" in app)
    check("前端有悬停说明回退链", "function targetHint(" in app and "ui.catHint." in app)
    check("前端折叠只切显示、不重渲染",
          "chip-extra" in app and "aria-expanded" in app)
    common_block = re.search(r"const COMMON_TARGETS = \[(.*?)\];", app, re.S)
    common_count = len(re.findall(r"'([^']+)'", common_block.group(1))) if common_block else 0
    check("常用清单在 1..12 之间", 0 < common_count <= 12, common_count)

    print(f"\n共 {checks} 项全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
