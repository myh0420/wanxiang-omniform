"""语言注册表与语言包加载。

设计约束：
- 语言包是纯 JSON，不执行任何脚本；内置包在 `locales/`，外部包在 `data/locales/`。
- 语言代码只接受注册表里出现的值；未知值回退到默认语言，不拼路径。
- 前端用 `ui.json`，后端错误用 `messages.json`；两者共用同一套目录结构。
- 找不到 key 时返回调用方给的 fallback，绝不把内部 key 直接显示给用户。
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from paths import EXTERNAL_LOCALES_DIR, LOCALES_DIR

LOGGER = logging.getLogger(__name__)

CODE_RE = re.compile(r"^[A-Za-z]{2,3}(?:-[A-Za-z0-9]{2,8})*$")
PLACEHOLDER_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True)
class LocaleInfo:
    """一种可用语言的元信息。"""

    code: str
    native_name: str
    english_name: str
    short_name: str
    direction: str = "ltr"
    completeness: float = 1.0
    status: str = "stable"
    fallback: str | None = None
    aliases: tuple[str, ...] = ()
    version: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "nativeName": self.native_name,
            "englishName": self.english_name,
            "shortName": self.short_name,
            "dir": self.direction,
            "completeness": self.completeness,
            "status": self.status,
            "fallback": self.fallback,
            "aliases": list(self.aliases),
            "version": self.version,
        }


@dataclass
class LocaleService:
    """读取 registry.json，按需加载某个语言的 ui/messages 词条。"""

    builtin_root: Path = LOCALES_DIR
    external_root: Path = EXTERNAL_LOCALES_DIR
    _languages: list[LocaleInfo] = field(default_factory=list, init=False)
    _default: str = "zh-CN"
    _fallback: list[str] = field(default_factory=list, init=False)
    _alias_map: dict[str, str] = field(default_factory=dict, init=False)
    _cache: dict[tuple[str, str], dict[str, str]] = field(default_factory=dict, init=False)

    def __post_init__(self) -> None:
        self.reload()

    # ---------------------------------------------------------------- 注册表
    def reload(self) -> None:
        """重新读取注册表；外部包覆盖同 code 的内置语言元信息。"""
        raw = self._read_json(self.builtin_root / "registry.json") or {}
        if not isinstance(raw, dict):
            raw = {}
        self._default = self._clean_code(raw.get("default")) or "zh-CN"
        self._fallback = self._clean_code_list(raw.get("fallback")) or ["en", "zh-CN"]

        merged: dict[str, LocaleInfo] = {}
        for item in raw.get("languages") or []:
            info = self._parse_info(item)
            if info:
                merged[info.code] = info
        external = self._read_json(self.external_root / "registry.json")
        if isinstance(external, dict):
            for item in external.get("languages") or []:
                info = self._parse_info(item)
                if info:
                    merged[info.code] = info

        if not merged:
            merged = {
                "zh-CN": LocaleInfo("zh-CN", "简体中文", "Chinese (Simplified)", "中文"),
                "en": LocaleInfo("en", "English", "English", "EN"),
            }
        self._languages = sorted(merged.values(), key=lambda x: (x.code != self._default, x.code))
        if self._default not in merged:
            self._default = self._languages[0].code
        self._alias_map = {}
        for info in self._languages:
            self._alias_map[info.code.lower()] = info.code
            for alias in info.aliases:
                self._alias_map[alias.lower()] = info.code
        self._cache.clear()

    @property
    def default(self) -> str:
        return self._default

    @property
    def languages(self) -> list[LocaleInfo]:
        return list(self._languages)

    def get(self, code: str | None) -> LocaleInfo | None:
        normalized = self.normalize(code, allow_auto=False)
        for info in self._languages:
            if info.code == normalized:
                return info
        return None

    def normalize(self, raw: object, *, allow_auto: bool = False) -> str | None:
        """把 zh / en-US / zh_hans 等写法归一化到注册表 code。"""
        if not isinstance(raw, str):
            return None
        value = raw.strip().replace("_", "-")
        if not value or len(value) > 35:
            return None
        if value.lower() == "auto":
            return "auto" if allow_auto else self._default
        if not CODE_RE.match(value):
            return None

        exact = self._alias_map.get(value.lower())
        if exact:
            return exact

        # 语言代码大小写不敏感；再按主语言匹配一次（例如 fr-CA → fr）。
        base = value.split("-", 1)[0].lower()
        for info in self._languages:
            if info.code.lower().split("-", 1)[0] == base:
                return info.code
        for alias, code in self._alias_map.items():
            if alias.split("-", 1)[0] == base:
                return code
        return None

    def is_supported(self, raw: object) -> bool:
        return self.normalize(raw) is not None

    def fallback_chain(self, code: str | None) -> list[str]:
        """返回去重后的回退链，不含 auto。"""
        normalized = self.normalize(code) or self._default
        chain: list[str] = []

        def add(item: str | None) -> None:
            value = self.normalize(item) if item else None
            if value and value not in chain:
                chain.append(value)

        add(normalized)
        info = self.get(normalized)
        if info and info.fallback:
            add(info.fallback)
        for item in self._fallback:
            add(item)
        add(self._default)
        return chain

    # ---------------------------------------------------------------- 词条
    def ui(self, code: str | None) -> dict[str, str]:
        return self._load_bundle(code, "ui.json")

    def messages(self, code: str | None) -> dict[str, str]:
        return self._load_bundle(code, "messages.json")

    def translate(self, code: str | None, key: str,
                  params: dict[str, Any] | None = None,
                  fallback: str | None = None) -> str:
        """按回退链取词条并替换 `{name}` 占位符。

        参数值可以是 `@other.key|原文`：先用同一条回退链翻译 `other.key`，
        取不到才用 `|` 后面的原文。字段名（"渲染精度"）这样就能跟着界面语言
        走，而不必让引擎知道当前语言——引擎只管给码和字段 key。
        """
        params = self._resolve_params(code, params or {})
        for candidate in self.fallback_chain(code):
            for bundle in (self.messages(candidate), self.ui(candidate)):
                value = bundle.get(key)
                if isinstance(value, str) and value:
                    return self._format(value, params)
        return fallback if fallback is not None else key

    def _resolve_params(self, code: str | None,
                        params: dict[str, Any]) -> dict[str, Any]:
        resolved: dict[str, Any] = {}
        for name, value in params.items():
            if isinstance(value, str) and value.startswith("@"):
                key, _, literal = value[1:].partition("|")
                text = self.translate(code, key, None, fallback=literal or key)
                resolved[name] = text
            else:
                resolved[name] = value
        return resolved

    def ui_payload(self, code: str | None = None) -> dict[str, Any]:
        code = self.normalize(code)
        return {
            "code": code,
            "ui": self.ui(code),
        }

    def registry_payload(self) -> dict[str, Any]:
        languages = []
        for info in self._languages:
            entry = info.as_dict()
            audit = self.audit(info.code)
            entry["completeness"] = audit["coverage"]["overall"]
            entry["coverage"] = audit["coverage"]
            languages.append(entry)
        return {
            "default": self._default,
            "fallback": list(self._fallback),
            "languages": languages,
        }

    def audit(self, code: str | None) -> dict[str, Any]:
        """比较目标语言与默认语言：缺词、多词、占位符不一致与覆盖率。

        覆盖率按默认语言的全部 UI/消息 key 计算，而不是相信 registry 里
        手写的 completeness；这样外部语言包少翻一半时接口不会谎报 1.0。
        """
        normalized = self.normalize(code) or self._default
        base_ui = self.ui(self._default)
        base_msg = self.messages(self._default)
        target_ui = self.ui(normalized)
        target_msg = self.messages(normalized)
        bundles = {
            "ui": self._audit_bundle(base_ui, target_ui),
            "messages": self._audit_bundle(base_msg, target_msg),
        }
        total = len(base_ui) + len(base_msg)
        present = sum(item["present"] for item in bundles.values())
        overall = round(present / total, 4) if total else 1.0
        return {
            "code": normalized,
            "default": self._default,
            "coverage": {
                "ui": round(bundles["ui"]["ratio"], 4),
                "messages": round(bundles["messages"]["ratio"], 4),
                "overall": overall,
                "missing": total - present,
            },
            "ui": bundles["ui"],
            "messages": bundles["messages"],
        }

    # ---------------------------------------------------------------- 内部
    def _load_bundle(self, code: str | None, filename: str) -> dict[str, str]:
        normalized = self.normalize(code) or self._default
        cache_key = (normalized, filename)
        if cache_key in self._cache:
            return self._cache[cache_key]
        data = self._read_json(self._bundle_path(normalized, filename))
        clean = self._clean_bundle(data)
        self._cache[cache_key] = clean
        return clean

    def _bundle_path(self, code: str, filename: str) -> Path | None:
        safe = self.normalize(code, allow_auto=False)
        if not safe or not CODE_RE.match(safe):
            return None
        for root in (self.external_root, self.builtin_root):
            path = root / safe / filename
            if path.is_file():
                return path
        return None

    @staticmethod
    def _clean_bundle(data: object) -> dict[str, str]:
        if not isinstance(data, dict):
            return {}
        out: dict[str, str] = {}
        for key, value in data.items():
            if isinstance(key, str) and isinstance(value, str):
                out[key] = value
        return out

    @staticmethod
    def _format(template: str, params: dict[str, Any]) -> str:
        def repl(match: re.Match[str]) -> str:
            name = match.group(1)
            value = params.get(name, match.group(0))
            return str(value)
        return PLACEHOLDER_RE.sub(repl, template)

    @staticmethod
    def _audit_bundle(base: dict[str, str],
                      target: dict[str, str]) -> dict[str, Any]:
        base_keys = set(base)
        target_keys = set(target)
        missing = sorted(base_keys - target_keys)
        extra = sorted(target_keys - base_keys)
        mismatches = []
        for key in sorted(base_keys & target_keys):
            source_ph = sorted(PLACEHOLDER_RE.findall(base[key]))
            target_ph = sorted(PLACEHOLDER_RE.findall(target[key]))
            if source_ph != target_ph:
                mismatches.append({
                    "key": key,
                    "source": source_ph,
                    "target": target_ph,
                })
        ratio = (len(base_keys & target_keys) / len(base_keys)
                 if base_keys else 1.0)
        return {
            "ratio": ratio,
            "present": len(base_keys & target_keys),
            "total": len(base_keys),
            "missing": missing,
            "extra": extra,
            "placeholder_mismatches": mismatches,
        }

    @classmethod
    def _parse_info(cls, item: object) -> LocaleInfo | None:
        if not isinstance(item, dict):
            return None
        code = cls._clean_code(item.get("code"))
        if not code:
            return None
        native = str(item.get("nativeName") or "").strip()
        english = str(item.get("englishName") or native).strip()
        if not native:
            return None
        direction = str(item.get("dir") or "ltr").lower()
        if direction not in ("ltr", "rtl"):
            direction = "ltr"
        try:
            completeness = max(0.0, min(1.0, float(item.get("completeness", 1.0))))
        except (TypeError, ValueError):
            completeness = 1.0
        status = str(item.get("status") or "stable").lower()
        if status not in ("stable", "beta", "experimental"):
            status = "stable"
        fallback = cls._clean_code(item.get("fallback"))
        aliases = cls._clean_code_list(item.get("aliases"))
        version = str(item.get("version") or "").strip()[:32] or None
        return LocaleInfo(
            code=code,
            native_name=native[:80],
            english_name=(english or native)[:80],
            short_name=str(item.get("shortName") or code)[:20],
            direction=direction,
            completeness=completeness,
            status=status,
            fallback=fallback,
            aliases=tuple(aliases),
            version=version,
        )

    @classmethod
    def _clean_code(cls, value: object) -> str | None:
        if not isinstance(value, str):
            return None
        raw = value.strip().replace("_", "-")
        if not raw or len(raw) > 35 or not CODE_RE.match(raw):
            return None
        return raw

    @classmethod
    def _clean_code_list(cls, value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        out: list[str] = []
        for item in value:
            code = cls._clean_code(item)
            if code and code not in out:
                out.append(code)
        return out

    @staticmethod
    def _read_json(path: Path | None) -> Any:
        if path is None or not path.is_file():
            return None
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            LOGGER.warning("语言包读取失败 %s: %s", path, exc)
            return None
