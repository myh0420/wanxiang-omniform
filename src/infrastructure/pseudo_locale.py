"""伪语言包生成：把一种真实语言膨胀成可读性差、长度更长的测试语言。

用途是布局回归：切换伪语言后，按钮、表格、任务卡如果有截断、重叠、
溢出或省略号位置错误，会比正常英文更容易暴露。生成物只写入外部语言
目录，不进入内置语言包，也不改变默认语言。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from infrastructure.locales import CODE_RE, PLACEHOLDER_RE, LocaleService

_OPEN = "⟦"
_CLOSE = "⟧"
_SUFFIX = "··"
_ACCENTS = {
    "a": "á", "b": "ƀ", "c": "ç", "d": "ð", "e": "é", "f": "ƒ",
    "g": "ğ", "h": "ĥ", "i": "í", "j": "ĵ", "k": "ķ", "l": "ĺ",
    "m": "ɱ", "n": "ñ", "o": "ó", "p": "þ", "q": "ǫ", "r": "ŕ",
    "s": "š", "t": "ţ", "u": "ú", "v": "ṽ", "w": "ŵ", "x": "ẋ",
    "y": "ý", "z": "ž",
    "A": "Á", "B": "Ɓ", "C": "Ç", "D": "Ð", "E": "É", "F": "Ƒ",
    "G": "Ğ", "H": "Ĥ", "I": "Í", "J": "Ĵ", "K": "Ķ", "L": "Ĺ",
    "M": "Ṁ", "N": "Ñ", "O": "Ó", "P": "Þ", "Q": "Ǫ", "R": "Ŕ",
    "S": "Š", "T": "Ţ", "U": "Ú", "V": "Ṽ", "W": "Ŵ", "X": "Ẋ",
    "Y": "Ý", "Z": "Ž",
}
_TABLE = str.maketrans(_ACCENTS)


def _transliterate(text: str) -> str:
    """只改普通文本段；双空格用于制造更长的排版压力。"""
    return text.translate(_TABLE).replace(" ", "  ")


def pseudo_text(text: str) -> str:
    """生成一条伪译文，保留所有 `{placeholder}` 原样。"""
    if not isinstance(text, str) or not text:
        return text
    parts: list[str] = []
    last = 0
    for match in PLACEHOLDER_RE.finditer(text):
        parts.append(_transliterate(text[last:match.start()]))
        parts.append(match.group(0))
        last = match.end()
    parts.append(_transliterate(text[last:]))
    return f"{_OPEN}{''.join(parts)}{_SUFFIX}{_CLOSE}"


def pseudo_bundle(bundle: dict[str, str]) -> dict[str, str]:
    """对整份 ui/messages 词条做伪翻译，key 集合不变。"""
    return {key: pseudo_text(value) for key, value in bundle.items()}


def build_pseudo_locale(
    service: LocaleService,
    *,
    source: str = "en",
    code: str = "qps",
) -> dict[str, Any]:
    """构造伪语言包内容与注册表条目，不写磁盘。"""
    source_code = service.normalize(source)
    if source_code is None:
        raise ValueError(f"未注册的源语言：{source}")
    if not CODE_RE.match(code):
        raise ValueError(f"非法语言代码：{code}")
    if service.get(code) is not None:
        raise ValueError(f"{code} 已是已注册语言，拒绝用伪语言覆盖")
    return {
        "code": code,
        "entry": {
            "code": code,
            "nativeName": "Pseudo (QPS)",
            "englishName": "Pseudo locale",
            "shortName": "QPS",
            "dir": "ltr",
            "completeness": 1.0,
            "status": "experimental",
            "fallback": source_code,
            "aliases": [],
        },
        "ui": pseudo_bundle(service.ui(source_code)),
        "messages": pseudo_bundle(service.messages(source_code)),
    }


def write_pseudo_locale(
    root: Path,
    service: LocaleService,
    *,
    source: str = "en",
    code: str = "qps",
) -> dict[str, Any]:
    """写入外部语言目录并合并 registry.json；同名 code 会被替换。"""
    data = build_pseudo_locale(service, source=source, code=code)
    root = Path(root)
    target = root / code
    target.mkdir(parents=True, exist_ok=True)
    for name in ("ui", "messages"):
        (target / f"{name}.json").write_text(
            json.dumps(data[name], ensure_ascii=False, indent=2, sort_keys=True)
            + "\n",
            encoding="utf-8",
        )

    registry_path = root / "registry.json"
    registry: dict[str, Any] = {}
    if registry_path.exists():
        try:
            loaded = json.loads(registry_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                registry = loaded
        except (OSError, json.JSONDecodeError):
            registry = {}
    languages = [
        item for item in registry.get("languages") or []
        if isinstance(item, dict) and item.get("code") != code
    ]
    languages.append(data["entry"])
    registry["schema"] = 1
    registry["languages"] = languages
    registry_path.write_text(
        json.dumps(registry, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return {
        "code": code,
        "path": str(target),
        "registry": str(registry_path),
        "ui": len(data["ui"]),
        "messages": len(data["messages"]),
    }
