"""界面语言包（ui.json）一致性：1.57.1 修的就是「界面词条只写了 messages.json」。

1.57.0 把 label.fontSubset / placeholder.fontSubset / label.advancedOptions /
placeholder.advancedOptions 只写进 locales/*/messages.json，但 web/i18n.js 的
applyAttributes() 读的是 locales/*/ui.json，于是页面上这两个标签会显示成
"label.fontSubset" 这样的键名。这里把「覆盖」与「两处同键同值」都钉住。
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

LANGS = ("zh-CN", "en", "ar")
UI_ATTR = re.compile(r'data-i18n(?:-placeholder)?="([^"]+)"')
NEW_KEYS = (
    "label.fontSubset", "placeholder.fontSubset",
    "label.advancedOptions", "placeholder.advancedOptions",
)

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


def load(lang: str, name: str) -> dict[str, str]:
    path = ROOT / "locales" / lang / name
    return json.loads(path.read_text(encoding="utf-8"))


def main() -> int:
    ui = {lang: load(lang, "ui.json") for lang in LANGS}
    msgs = {lang: load(lang, "messages.json") for lang in LANGS}

    counts = {lang: len(ui[lang]) for lang in LANGS}
    check("三语 ui.json 词条数一致", len(set(counts.values())) == 1, counts)

    for key in NEW_KEYS:
        for lang in LANGS:
            value = ui[lang].get(key)
            check(f"{lang} ui.json 有 {key} 且非空", bool(value), value)

    html = (ROOT / "web" / "index.html").read_text(encoding="utf-8", errors="replace")
    used = set(UI_ATTR.findall(html))
    check("index.html 至少扫到 300 个界面键", len(used) > 300, len(used))
    for lang in LANGS:
        missing = sorted(key for key in used if key not in ui[lang])
        check(f"{lang} ui.json 覆盖 index.html 全部界面键", not missing, missing[:8])

    drift = []
    for key in sorted(used):
        for lang in LANGS:
            if key in ui[lang] and key in msgs[lang] and ui[lang][key] != msgs[lang][key]:
                drift.append((key, lang, ui[lang][key], msgs[lang][key]))
    check("界面键与后端词条同键同值", not drift, drift[:4])

    # placeholder 里举例的选项键必须是真的：图片引擎读的是 max_edge，
    # 1.57.0 一度写成不存在的 image_max_side。
    for lang in LANGS:
        text = ui[lang]["placeholder.advancedOptions"]
        check(f"{lang} 高级参数示例用的是真键 max_edge",
              "max_edge" in text and "image_max_side" not in text, text)

    # 前端真的会读 ui.json：i18n.js 里保有 /locales/<code>/ui.json 的请求
    i18n = (ROOT / "web" / "i18n.js").read_text(encoding="utf-8", errors="replace")
    check("i18n.js 从 ui.json 取词条", "ui.json" in i18n)

    print(f"\n共 {checks} 项全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
