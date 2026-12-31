"""错误码审计：源码里发出的码 ↔ 三语词条 ↔ 占位符一致性。

用法：python scripts/error_code_audit.py [--json] [--allow-orphans]

三类问题：
1. 源码发出、词条缺失（非中文界面只能回退中文原文）；
2. 词条存在、源码里找不到任何引用（多半是改名后遗留）；
3. 三语占位符不一致（如 zh 有 {detail}、ar 漏掉，格式化后信息丢失）。

判定“发出”的方式偏保守：只认 `code="x.y"` 关键字，加上 `errors.py` 三张
表里的码——`media.param.*` 这类由函数算出来的码不会被误算成孤儿，所以孤儿
清单要看一眼再用，`--allow-orphans` 可让它不算失败。
"""
from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
LOCALES = ROOT / "locales"
LANGS = ("zh-CN", "en", "ar")

CODE_SHAPE = re.compile(r"^[a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+$")
CODE_KW = re.compile(r"""code\s*=\s*["']([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)["']""")
# params 里的 "@field.render_dpi|渲染精度"：词条 key 内嵌在参数值里
AT_KEY = re.compile(r"@([a-z][a-z0-9_]*(?:\.[a-z0-9_]+)+)\|")
PATTERN_NAMES = {"_EXACT", "_PATTERNS", "_NEEDLES"}
# 发错误码的函数名：`self._err(400, "http.xxx")` 这种「码在第二个位置参数」的写法
# 以前只算作「字面量出现过」，不算「源码发出」——于是它缺词条时审计照样说齐全。
# 这个盲区是实测撞出来的：新加的 `_err(500, "http.history_delete_failed")` 没词条，
# 审计仍然报「与后端一致」。
EMITTERS = {"_err", "_fail", "_error", "fail", "err"}
WEB = ROOT / "web"
# 界面取词条的两种写法：data-i18n="x.y" 与 t('x.y')
I18N_ATTR = re.compile(r'data-i18n(?:-placeholder)?="([^"]+)"')
T_CALL = re.compile(r"\bt\(\s*'([^']+)'")


def load_messages(lang: str) -> dict[str, str]:
    path = LOCALES / lang / "messages.json"
    return json.loads(path.read_text(encoding="utf-8"))


def load_ui(lang: str) -> dict[str, str]:
    """前端运行时语言包：web/i18n.js 的 applyAttributes() 只读这一份。"""
    path = LOCALES / lang / "ui.json"
    return json.loads(path.read_text(encoding="utf-8"))


def scan_html_keys() -> set[str]:
    """index.html 里 data-i18n / data-i18n-placeholder 用到的键（取自 ui.json 的那一类）。"""
    path = WEB / "index.html"
    if not path.is_file():
        return set()
    return set(I18N_ATTR.findall(path.read_text(encoding="utf-8", errors="replace")))


def scan_sources() -> tuple[dict[str, set[str]], set[str], set[str]]:
    """返回 (显式发出的码 → 文件, 源码里出现过的点号字面量, 拼接用的命名空间前缀)。"""
    emitted: dict[str, set[str]] = {}
    literals: set[str] = set()
    prefixes: set[str] = set()
    for path in sorted(SRC.rglob("*.py")):
        text = path.read_text(encoding="utf-8", errors="replace")
        codes = set(CODE_KW.findall(text))
        if path.name == "errors.py":
            tree = ast.parse(text)
            for node in ast.walk(tree):
                if isinstance(node, ast.Assign) and any(
                    getattr(target, "id", "") in PATTERN_NAMES
                    for target in node.targets
                ):
                    segment = ast.get_source_segment(text, node) or ""
                    codes |= {item for item in re.findall(r'"([a-z][a-z0-9_.]+)"', segment)
                              if CODE_SHAPE.match(item)}
        for code in codes:
            emitted.setdefault(code, set()).add(path.name)
        literals |= {item for item in AT_KEY.findall(text) if CODE_SHAPE.match(item)}
        try:
            tree = ast.parse(text)
        except SyntaxError:
            continue
        for node in ast.walk(tree):
            if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
                continue
            value = node.value
            if CODE_SHAPE.match(value):
                literals.add(value)
            elif value.endswith(".") and re.fullmatch(r"[a-z][a-z0-9_]*\.", value):
                prefixes.add(value)   # f"name.{key}" 这类拼接
        for code in _positional_codes(tree):
            emitted.setdefault(code, set()).add(path.name)
    return emitted, literals, prefixes


def _positional_codes(tree: ast.AST) -> set[str]:
    """`_err(400, "http.x")` 这类「码是位置参数」的调用：把它算成「源码发出」。

    只认形状像错误码的字符串常量（`x.y` 小写点号），文案里的普通句子不会被误收。
    """
    found: set[str] = set()
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        name = getattr(func, "attr", None) or getattr(func, "id", None)
        if name not in EMITTERS:
            continue
        for arg in node.args:
            if isinstance(arg, ast.Constant) and isinstance(arg.value, str) \
                    and CODE_SHAPE.match(arg.value):
                found.add(arg.value)
    return found


def scan_web() -> set[str]:
    """前端用到的词条键：界面文案和错误码共用同一份 messages.json。"""
    keys: set[str] = set()
    if not WEB.is_dir():
        return keys
    for pattern in ("*.html", "*.js"):
        for path in WEB.glob(pattern):
            text = path.read_text(encoding="utf-8", errors="replace")
            keys |= set(I18N_ATTR.findall(text))
            keys |= {item for item in T_CALL.findall(text)
                     if CODE_SHAPE.match(item)}
    return keys


def main() -> int:
    parser = argparse.ArgumentParser(description="错误码审计")
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    parser.add_argument("--allow-orphans", action="store_true",
                        help="孤儿码不算失败（默认算）")
    args = parser.parse_args()

    messages = {lang: load_messages(lang) for lang in LANGS}
    ui = {lang: load_ui(lang) for lang in LANGS}
    emitted, literals, prefixes = scan_sources()
    all_keys = set().union(*(set(m) for m in messages.values()))

    missing = {
        code: [lang for lang in LANGS if code not in messages[lang]]
        for code in sorted(emitted)
        if any(code not in messages[lang] for lang in LANGS)
    }
    referenced = set(emitted) | literals | scan_web()
    # f"name.{key}"、f"pdf.{suffix}" 这类拼接：字面量只留下面向命名空间的前缀
    orphans = sorted(
        code for code in all_keys - referenced
        if not any(code.startswith(prefix) for prefix in prefixes)
    )

    broken: list[dict] = []
    for code in sorted(all_keys):
        per_lang: dict[str, set[str]] = {}
        for lang in LANGS:
            text = messages[lang].get(code)
            if text is not None:
                per_lang[lang] = set(re.findall(r"\{(\w+)\}", text))
        if per_lang and any(names != next(iter(per_lang.values()))
                            for names in per_lang.values()):
            broken.append({"code": code,
                           **{lang: sorted(names) for lang, names in per_lang.items()}})

    ok = not missing and not broken and (args.allow_orphans or not orphans)
    # 界面词条走 ui.json，后端词条走 messages.json；1.57.0 曾把 4 条界面词条只写进
    # messages.json，界面就显示成 "label.fontSubset" 这样的键名。两条检查把它钉死：
    # ① index.html 用到的每个 data-i18n 键，三语 ui.json 都必须有；
    # ② 同一个键若两处都写，值必须一致，避免改了这边忘那边。
    html_keys = scan_html_keys()
    ui_missing = {
        key: [lang for lang in LANGS if key not in ui[lang]]
        for key in sorted(html_keys)
        if any(key not in ui[lang] for lang in LANGS)
    }
    ui_drift = []
    for key in sorted(html_keys):
        rows = [(lang, ui[lang][key], messages[lang][key]) for lang in LANGS
                if key in ui[lang] and key in messages[lang]]
        if any(ui_text != msg_text for _, ui_text, msg_text in rows):
            ui_drift.append({"key": key,
                             **{lang: ui_text for lang, ui_text, _ in rows}})
    ok = ok and not ui_missing and not ui_drift

    if args.json:
        print(json.dumps({
            "ok": ok,
            "emitted": len(emitted),
            "messages": {lang: len(messages[lang]) for lang in LANGS},
            "ui": {lang: len(ui[lang]) for lang in LANGS},
            "missing": missing,
            "orphans": orphans,
            "placeholder_mismatch": broken,
            "ui_missing": ui_missing,
            "ui_drift": ui_drift,
        }, ensure_ascii=False, indent=2))
        return 0 if ok else 2

    print(f"显式 code= 的码 {len(emitted)} 个；源码引用的码字面量 {len(literals)} 个；"
          f"词条 zh={len(messages['zh-CN'])} en={len(messages['en'])} ar={len(messages['ar'])}；"
          f"界面词条 zh={len(ui['zh-CN'])} en={len(ui['en'])} ar={len(ui['ar'])}")
    if missing:
        print(f"\n[缺词条] {len(missing)} 个：")
        for code, lack in missing.items():
            print(f"  {code}  缺 {'/'.join(lack)}  （{', '.join(sorted(emitted[code]))}）")
    if orphans:
        print(f"\n[孤儿码] {len(orphans)} 个（词条有、源码没引用）：")
        for code in orphans:
            print(f"  {code}")
    if broken:
        print(f"\n[占位符不一致] {len(broken)} 个：")
        for item in broken:
            print(f"  {item['code']}  {item}")
    if ui_missing:
        print(f"\n[界面缺词条] {len(ui_missing)} 个（index.html 用了、ui.json 没有）：")
        for key, lack in ui_missing.items():
            print(f"  {key}  缺 {'/'.join(lack)}")
    if ui_drift:
        print(f"\n[界面与后端词条不一致] {len(ui_drift)} 个（同键两处值不同）：")
        for item in ui_drift:
            print(f"  {item['key']}  {item}")
    if ok:
        print("\n审计通过：无缺词条、无占位符不一致、界面词条齐全且与后端一致" +
              ("（孤儿码已忽略）" if orphans else ""))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
