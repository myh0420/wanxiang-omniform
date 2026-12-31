"""界面皮肤：四套皮肤都动结构，不只是换色；换肤不刷新、不闪、手机页也拿得到。

这几个点都是踩过的坑，钉住免得改回去：
- `<head>` 里没有那段早脚本，首屏会先闪一下默认配色再切过来；
- 皮肤表只改配色不改结构信号（边宽/切角/投影/字体节奏）就是同一套模板换色；
- 半透明令牌散落在组件里，换肤时压不过页面自己的内联样式；
- `backdrop-filter` 在部分渲染环境里会让整块元素不绘制（实测截图一片空白），
  皮肤表里不许再用它当结构信号；
- 手机页的局域网白名单是路由级的，漏加 `/skins.css` 手机打开就是无皮肤的裸页。
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
sys.path.insert(0, str(ROOT / "src"))

from interfaces import lan  # noqa: E402

SKINS = ("neon", "deck", "aurora")
TOKENS = (
    "bg", "surface", "surface-2", "surface-3", "ink", "ink-2", "ink-3",
    "line", "line-soft", "muted", "teal-500", "teal-600", "teal-50",
    "warn-ink", "verify-ink", "verify-bg", "toast-bg", "toast-ink",
    "paper", "code-bg", "radius",
)


def html() -> str:
    return (WEB / "index.html").read_text(encoding="utf-8")


def skins_css() -> str:
    return (WEB / "skins.css").read_text(encoding="utf-8")


def app_js() -> str:
    return (WEB / "app.js").read_text(encoding="utf-8")


def block(name: str) -> str:
    match = re.search(rf'html\[data-skin="{name}"\] \{{(.*?)\n\}}', skins_css(), re.S)
    assert match, f"缺少 {name} 皮肤的令牌块"
    return match.group(1)


def test_skins_css_linked_after_app_css() -> None:
    text = html()
    app_at = text.index('href="/app.css"')
    skin_at = text.index('href="/skins.css"')
    assert app_at < skin_at, "皮肤表必须排在 app.css 之后，同特异性才压得住默认令牌"


def test_head_script_sets_skin_before_paint() -> None:
    text = html()
    head = text[: text.index("</head>")]
    assert "omniform.skin" in head, "首屏防闪脚本必须读 localStorage 里的皮肤名"
    assert head.index("data-skin") < len(head), "脚本要把 data-skin 挂到 <html> 上"
    # 脚本里得有一份合法皮肤名单兜底，写错名字就当默认
    for name in ("paper", *SKINS):
        assert f"'{name}'" in head, f"名单里少了 {name}"


def test_each_skin_defines_whole_token_set() -> None:
    for name in SKINS:
        body = block(name)
        missing = [token for token in TOKENS if f"--{token}:" not in body]
        assert not missing, f"{name} 缺令牌：{missing}"
        assert "color-scheme:" in body, f"{name} 要声明 color-scheme，滚动条/控件才跟得上"


def test_paper_is_untouched_default() -> None:
    assert not re.search(r'html\[data-skin="paper"\]\s*\{', skins_css()), \
        "素纸就是 app.css 原样，不该再压一层令牌，否则「回头路」也没了"


def test_skins_change_structure_not_only_color() -> None:
    """每套皮肤都要有自己的结构信号，不能只是换色。"""
    css = skins_css()
    signals = {
        # 切角 / 描边粗细 -> 轮廓被切掉一块
        "neon": ("clip-path", "repeating-linear-gradient(135deg"),
        # 硬投影偏移 / 直角 / 等宽数字
        "deck": ("0 rgba(76, 224, 183", "font-num", "::before"),
        # 大圆角 / 内高光 / 光斑
        "aurora": ("inset 0 1px 0", "border-radius: 18px", "radial-gradient"),
    }
    for name, marks in signals.items():
        for mark in marks:
            assert mark in css, f"{name} 缺少结构信号：{mark}"


def test_no_backdrop_filter_in_skins() -> None:
    assert "backdrop-filter" not in skins_css(), (
        "backdrop-filter 在部分渲染环境里会让整块元素不绘制（实测白屏），"
        "皮肤的分层改用手写叠加色与内高光"
    )


def test_switcher_wiring_in_js() -> None:
    js = app_js()
    assert "omniform.skin" in js, "皮肤名要落 localStorage"
    assert "function applySkin" in js and "function initSkins" in js
    assert "aria-checked" in js, "色块的选中态要同步给读屏"
    skin_part = js[js.index("function applySkin"):js.index("function initSkins")]
    assert "location.reload" not in skin_part, "换肤不许刷新页面（会丢当前任务列表）"
    assert "data-skin" in js, "切换要落到 <html data-skin> 上"


def test_skin_labels_in_all_locales() -> None:
    keys = ["settings.skin", "settings.skinHint"]
    keys += [f"skin.{name}" for name in ("neon", "deck", "aurora", "paper")]
    keys += [f"skin.{name}Note" for name in ("neon", "deck", "aurora", "paper")]
    for code in ("zh-CN", "en", "ar"):
        data = json.loads((ROOT / "locales" / code / "ui.json").read_text(encoding="utf-8"))
        for key in keys:
            assert data.get(key), f"{code} 缺词条 {key}"
            assert "\n" not in data[key], f"{code} 的 {key} 值里有换行"


def test_css_not_swallowed_by_stray_comment() -> None:
    """注释多打一个 `*/`，浏览器会把后面好几条规则整段丢掉——而且不报错。

    本轮就栽过：文件头注释收尾写了两次，`.skin-list` 等规则一起失效，
    界面没塌，只是布局变了个样，很难看出来。这里把「去掉注释后还剩 `*/`」
    与括号不配平都钉成失败。
    """
    text = skins_css()
    stripped = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    assert "*/" not in stripped, "注释外面多了 `*/`：后面成片的规则会被整段吃掉"
    assert stripped.count("{") == stripped.count("}"), "花括号不配平"
    assert stripped.count("(") == stripped.count(")"), "圆括号不配平"


def test_lan_allows_skins_css() -> None:
    assert lan.allow_method("/skins.css", "GET"), "手机页会拿不到皮肤表"
    source = (ROOT / "src" / "interfaces" / "web_api.py").read_text(encoding="utf-8")
    assert 'route == "/skins.css"' in source, "本机服务也要把 /skins.css 发出去"


if __name__ == "__main__":
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print("ok", name)
