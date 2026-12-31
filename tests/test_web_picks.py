"""自绘下拉：原生 select 的列表由操作系统画，深色皮肤下照样弹一张白卡。

钉住这几条，免得又被改回原生控件：
- 原生 select 必须收起来当数据源（`.pick-native`），否则会出现两套观感；
- 看得见的那枚按钮要带着原下拉的类名，宽度/弹性规则才跟着原样式走；
- 触发器的标签要跟 `.value` 的写入同步（脚本里直接赋值不会触发 change）；
- 视图是整块 `hidden` 切换的，藏在里面的下拉露出来时要能接上；
- 弹层的颜色只许走 `--menu-bg` / `--menu-shadow`，并且三套深色皮肤都给了值。
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"


def app_css() -> str:
    return (WEB / "app.css").read_text(encoding="utf-8")


def skins_css() -> str:
    return (WEB / "skins.css").read_text(encoding="utf-8")


def app_js() -> str:
    return (WEB / "app.js").read_text(encoding="utf-8")


def test_pick_rules_exist_and_use_tokens_only() -> None:
    css = app_css()
    for selector in (".pick-native", ".pick-trigger", ".pick-menu", ".pick-option"):
        assert selector in css, f"app.css 缺 {selector} 规则"
    start = css.index("/* —— 自绘下拉 ——")
    end = css.index(".pick-option[disabled]")
    chunk = css[start:end]
    assert "#" not in chunk, "下拉样式里不许写裸色值，换肤会管不到"
    assert "rgba(" not in chunk, "下拉样式里的半透明色也要走令牌"


def test_menu_tokens_defined_for_default_and_dark_skins() -> None:
    css = app_css()
    root = css[css.index(":root {"): css.index("\n}", css.index(":root {"))]
    for token in ("--menu-bg:", "--menu-shadow:"):
        assert token in root, f":root 缺 {token}"
    skins = skins_css()
    for name in ("neon", "deck", "aurora"):
        block = re.search(rf'html\[data-skin="{name}"\] \{{(.*?)\n\}}', skins, re.S)
        assert block, f"缺 {name} 皮肤块"
        for token in ("--menu-bg:", "--menu-shadow:"):
            assert token in block.group(1), f"{name} 皮肤缺 {token}，弹层会落回浅色默认"


def test_native_select_is_replaced_by_drawn_trigger() -> None:
    js = app_js()
    assert "sel.classList.add('pick-native')" in js, "原生 select 要收起来，只当数据源"
    assert "sel.parentNode.insertBefore(trigger, sel.nextSibling)" in js, \
        "触发器要插在原位，flex 顺序与宽度才不变"
    assert "`${sel.className ? `${sel.className} ` : ''}pick-trigger`" in js, \
        "触发器要沿用原下拉的类名，否则 .text-input 的宽度/弹性全丢"
    assert ".pick-native { display: none !important; }" in app_css()


def test_trigger_label_follows_programmatic_value() -> None:
    js = app_js()
    assert "Object.getOwnPropertyDescriptor(HTMLSelectElement.prototype, 'value')" in js, \
        "脚本直接写 sel.value 不触发事件，标签只能靠钩 setter 跟上"
    assert "new MutationObserver(sync)" in js, "选项文字会随语言包换掉，标签要盯子树"
    assert "sel.dispatchEvent(new Event('change', { bubbles: true }))" in js, \
        "选中后要派 change，既有监听（保存设置等）才照旧生效"


def test_hidden_views_are_enhanced_when_they_show() -> None:
    js = app_js()
    assert "if (sel.hidden || sel.closest('[hidden]')) return;" in js, \
        "藏着的下拉先别接，等视图露出来"
    assert "else if (!record.target.hidden) enhanceSelects(record.target);" in js, \
        "视图是整块 hidden 切换的，露出来时要把里面的下拉全部接上"
    assert "enhanceSelects(document);" in js, "初始化时先扫一遍（首页那批）"


def test_menu_closes_on_outside_scroll_and_escape() -> None:
    js = app_js()
    assert "document.addEventListener('scroll', () => closePick(), true);" in js, \
        "弹层是 fixed 定位，页面一滚就会飘，必须收起"
    assert "ev.key === 'Escape'" in js and "ev.key === 'ArrowDown'" in js, \
        "键盘要能上下走、能 Esc 退出"
    assert "if (open.menu.contains(ev.target) || open.trigger.contains(ev.target)) return;" in js, \
        "点弹层自己不能当成「点外面」"


def test_menu_places_itself_within_viewport() -> None:
    js = app_js()
    assert "Math.min(box.left, Math.max(8, window.innerWidth - width - 8))" in js, \
        "靠右的下拉（右侧栏）展开会出屏，左边要往回压"
    assert "menu.style.bottom = `${window.innerHeight - box.top + 4}px`;" in js, \
        "下面放不开时要往上翻"


def _keydown_branch(js: str, start_marker: str, end_marker: str) -> str:
    start = js.index(start_marker)
    return js[start: js.index(end_marker, start)]


def test_type_ahead_keeps_native_select_habit() -> None:
    """原生 select 支持按首字母跳、连打按前缀匹配，换成自绘后这条不能悄悄消失。"""
    js = app_js()
    assert "function typeAheadPick(ev)" in js, "缺首字母/连打跳转"
    branch = _keydown_branch(js, "} else {\n      typeAheadPick(ev);", "  });")
    assert "typeAheadPick(ev)" in branch, "菜单按键要落到 typeAheadPick 上"
    head = js[js.index("const pickType = { buffer: '', at: 0 };"):]
    assert "if (now - pickType.at > 600) pickType.buffer = '';" in head, \
        "连打的缓冲要超时清空，否则第二次输入永远匹配不上"
    assert "ev.key.length !== 1" in head, "只接单个可打印字符，别把方向键抢走"
    assert "target.focus({ preventScroll: true });" in head, "匹配到要挪焦点到那一项"


def test_tab_closing_menu_hands_focus_to_trigger() -> None:
    """菜单一删焦点就掉到 body，再按 Tab 会从页首重新走 —— 必须先交回触发器。"""
    branch = _keydown_branch(app_js(), "} else if (ev.key === 'Tab') {", "} else {")
    assert "owner.focus()" in branch, "Tab 收起菜单后焦点要回到触发器"
    assert "preventDefault" not in branch, \
        "别拦 Tab 的默认动作，让浏览器从触发器往后算下一站"


def test_page_keys_and_labelled_ids() -> None:
    js = app_js()
    assert "stepPick(ev, 8)" in js and "stepPick(ev, -8)" in js, "长列表要能 PageUp/PageDown"
    assert "const pickId = `pick-${++pickSeq}`;" in js, "每枚触发器要有唯一 id"
    assert "trigger.setAttribute('aria-controls', menu.id);" in js, \
        "组合框要声明它控制哪个列表"
    assert "menu.setAttribute('aria-labelledby', pickId);" in js, \
        "弹层没有可读名字，要靠触发器的 id 借过来"

