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
WEB = ROOT / "web"
# 界面取词条的两种写法：data-i18n="x.y" 与 t('x.y')
I18N_ATTR = re.compile(r'data-i18n(?:-placeholder)?="([^"]+)"')
T_CALL = re.compile(r"\bt\(\s*'([^']+)'")


def load_messages(lang: str) -> dict[str, str]:
    path = LOCALES / lang / "messages.json"
    return json.loads(path.read_text(encoding="utf-8"))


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
    return emitted, literals, prefixes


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
    if args.json:
        print(json.dumps({
            "ok": ok,
            "emitted": len(emitted),
            "messages": {lang: len(messages[lang]) for lang in LANGS},
            "missing": missing,
            "orphans": orphans,
            "placeholder_mismatch": broken,
        }, ensure_ascii=False, indent=2))
        return 0 if ok else 2

    print(f"显式 code= 的码 {len(emitted)} 个；源码引用的码字面量 {len(literals)} 个；"
          f"词条 zh={len(messages['zh-CN'])} en={len(messages['en'])} ar={len(messages['ar'])}")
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
    if ok:
        print("\n审计通过：无缺词条、无占位符不一致" +
              ("（孤儿码已忽略）" if orphans else ""))
    return 0 if ok else 2


if __name__ == "__main__":
    sys.exit(main())
