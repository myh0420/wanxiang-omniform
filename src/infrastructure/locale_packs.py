"""语言包安装包：打包、校验、安装与卸载。

包是一个普通 zip，只允许三个条目：
- omniform-locale.json：清单、版本、文件 sha256
- ui.json / messages.json：词条

安装只写入 `data/locales/<code>/` 并合并外部 registry；不执行包内脚本，
不接受路径、符号链接或未声明的文件。在线下载、签名校验与目录管理在
`infrastructure.locale_store`。
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import zipfile
from pathlib import Path
from typing import Any

from infrastructure.locales import CODE_RE, LocaleService

MANIFEST_NAME = "omniform-locale.json"
BUNDLE_NAMES = ("ui.json", "messages.json")
SCHEMA = 1
MAX_PACK_BYTES = 16 * 1024 * 1024
MAX_BUNDLE_BYTES = 4 * 1024 * 1024
MAX_KEYS = 4000
MAX_KEY_LENGTH = 120
MAX_VALUE_LENGTH = 20000


class LocalePackError(ValueError):
    """安装包格式或内容不合法。"""


def _json_bytes(data: Any) -> bytes:
    return (json.dumps(data, ensure_ascii=False, indent=2,
                       sort_keys=True) + "\n").encode("utf-8")


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def build_pack(code: str, ui: dict[str, str], messages: dict[str, str],
               metadata: dict[str, Any], *, version: str = "1.0.0",
               author: str = "") -> bytes:
    """把词条与元信息打成可校验的 zip 字节。"""
    if not CODE_RE.match(code or ""):
        raise LocalePackError(f"语言代码不合法：{code}")
    if not isinstance(ui, dict) or not isinstance(messages, dict):
        raise LocalePackError("ui 与 messages 必须是 JSON 对象")
    bundle_bytes = {"ui.json": _json_bytes(ui),
                    "messages.json": _json_bytes(messages)}
    manifest = {
        "schema": SCHEMA,
        "code": code,
        "nativeName": str(metadata.get("nativeName") or code)[:80],
        "englishName": str(metadata.get("englishName") or code)[:80],
        "shortName": str(metadata.get("shortName") or code)[:20],
        "dir": "rtl" if str(metadata.get("dir") or "").lower() == "rtl" else "ltr",
        "fallback": metadata.get("fallback"),
        "aliases": list(metadata.get("aliases") or []),
        "status": str(metadata.get("status") or "stable"),
        "version": str(version or "1.0.0")[:32],
        "author": str(author or "")[:80],
        "files": {name: _sha256(data) for name, data in bundle_bytes.items()},
    }
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        _write_entry(zf, MANIFEST_NAME, _json_bytes(manifest))
        for name, data in bundle_bytes.items():
            _write_entry(zf, name, data)
    return out.getvalue()


def _write_entry(zf: zipfile.ZipFile, name: str, data: bytes) -> None:
    info = zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0))
    info.compress_type = zipfile.ZIP_DEFLATED
    info.external_attr = 0o644 << 16
    zf.writestr(info, data)


def _clean_bundle(data: Any, name: str) -> dict[str, str]:
    if not isinstance(data, dict):
        raise LocalePackError(f"{name} 必须是 JSON 对象")
    if len(data) > MAX_KEYS:
        raise LocalePackError(f"{name} 词条过多")
    out: dict[str, str] = {}
    for key, value in data.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise LocalePackError(f"{name} 的 key/value 必须是字符串")
        if not key or len(key) > MAX_KEY_LENGTH or len(value) > MAX_VALUE_LENGTH:
            raise LocalePackError(f"{name} 存在过长或空词条")
        out[key] = value
    return out


def read_pack(data: bytes) -> dict[str, Any]:
    """读取并做结构校验，不检查翻译内容。"""
    if len(data) > MAX_PACK_BYTES:
        raise LocalePackError("语言包超过 16 MB 上限")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            expected = {MANIFEST_NAME, *BUNDLE_NAMES}
            if names != expected:
                raise LocalePackError(
                    f"语言包只能包含 {', '.join(sorted(expected))}")
            infos = {info.filename: info for info in zf.infolist()}
            if len(infos) != len(zf.infolist()):
                raise LocalePackError("语言包包含重复条目")
            for name in expected:
                info = infos[name]
                if info.is_dir() or info.file_size > MAX_BUNDLE_BYTES:
                    raise LocalePackError(f"{name} 是目录或超过 4 MB")
                if (info.external_attr >> 16) & 0o170000 == 0o120000:
                    raise LocalePackError(f"{name} 不允许符号链接")
            manifest = json.loads(zf.read(MANIFEST_NAME).decode("utf-8"))
            if not isinstance(manifest, dict) or manifest.get("schema") != SCHEMA:
                raise LocalePackError("语言包清单版本不支持")
            code = manifest.get("code")
            if not isinstance(code, str) or not CODE_RE.match(code):
                raise LocalePackError(f"语言代码不合法：{code}")
            files = manifest.get("files")
            if not isinstance(files, dict):
                raise LocalePackError("语言包清单缺少 files")
            bundles = {}
            for name in BUNDLE_NAMES:
                raw = zf.read(name)
                if _sha256(raw) != str(files.get(name) or ""):
                    raise LocalePackError(f"{name} 校验和不匹配")
                bundles[name] = _clean_bundle(
                    json.loads(raw.decode("utf-8")), name)
    except (OSError, RuntimeError, zipfile.BadZipFile, ValueError) as exc:
        if isinstance(exc, LocalePackError):
            raise
        raise LocalePackError(f"语言包无法读取：{exc}") from exc
    return {
        "manifest": manifest,
        "ui": bundles["ui.json"],
        "messages": bundles["messages.json"],
    }


def verify_pack(data: bytes, service: LocaleService | None = None) -> dict[str, Any]:
    """在结构校验之上，检查占位符是否与默认语言一致。"""
    pack = read_pack(data)
    svc = service or LocaleService()
    base_ui = svc.ui(svc.default)
    base_msg = svc.messages(svc.default)
    for name, base, target in (
            ("ui.json", base_ui, pack["ui"]),
            ("messages.json", base_msg, pack["messages"])):
        audit = svc._audit_bundle(base, target)
        if audit["placeholder_mismatches"]:
            first = audit["placeholder_mismatches"][0]
            raise LocalePackError(
                f"{name}.{first['key']} 占位符不一致："
                f"{first['source']} != {first['target']}")
    return pack


def install_pack(data: bytes, external_root: Path, *,
                 force: bool = False) -> dict[str, Any]:
    """安装到外部语言包目录，并合并 registry.json。"""
    pack = verify_pack(data)
    manifest = pack["manifest"]
    code = manifest["code"]
    root = Path(external_root)
    target = root / code
    if target.exists() and not force:
        raise LocalePackError(f"{code} 已存在；覆盖请加 --force")

    registry_path = root / "registry.json"
    old_registry = registry_path.read_bytes() if registry_path.is_file() else None
    old_files = {
        name: (target / name).read_bytes()
        for name in BUNDLE_NAMES if (target / name).is_file()
    }
    try:
        target.mkdir(parents=True, exist_ok=True)
        for name in BUNDLE_NAMES:
            _atomic_write(target / name, _json_bytes(pack[name.removesuffix(".json")]))
        _atomic_write(registry_path, _json_bytes(
            _merge_registry(root, manifest)))
    except Exception:
        for name in BUNDLE_NAMES:
            path = target / name
            if name in old_files:
                _atomic_write(path, old_files[name])
            elif path.exists():
                path.unlink()
        if old_registry is None:
            registry_path.unlink(missing_ok=True)
        else:
            _atomic_write(registry_path, old_registry)
        raise
    return {
        "code": code,
        "version": manifest.get("version"),
        "path": str(target),
        "ui": len(pack["ui"]),
        "messages": len(pack["messages"]),
    }


def uninstall_pack(code: str, external_root: Path) -> dict[str, Any]:
    """删除外部语言包并从 registry 移除。

    内置语言包不能卸载；目录先改名为备份，registry 写成功后再删除备份，
    写失败则恢复目录与旧 registry。
    """
    if not CODE_RE.match(code or ""):
        raise LocalePackError(f"语言代码不合法：{code}")
    root = Path(external_root)
    target = root / code
    registry_path = root / "registry.json"
    if not target.is_dir():
        raise LocalePackError(f"{code} 不是已安装的外部语言包")

    old_registry = registry_path.read_bytes() if registry_path.is_file() else None
    backup = root / f".{code}.uninstall"
    if backup.exists():
        _remove_tree(backup)
    target.rename(backup)
    try:
        if old_registry is not None:
            _atomic_write(registry_path, _json_bytes(
                _registry_without(code, old_registry)))
    except Exception:
        if target.exists():
            _remove_tree(target)
        backup.rename(target)
        if old_registry is None:
            registry_path.unlink(missing_ok=True)
        else:
            _atomic_write(registry_path, old_registry)
        raise
    _remove_tree(backup)
    return {"code": code, "path": str(target)}


def _registry_without(code: str, raw: bytes) -> dict[str, Any]:
    """从旧 registry 删除一个语言；不重新读取文件，避免卸载过程互相覆盖。"""
    try:
        loaded = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        loaded = {}
    if not isinstance(loaded, dict):
        loaded = {}
    languages = loaded.get("languages")
    if not isinstance(languages, list):
        languages = []
    loaded["schema"] = loaded.get("schema", SCHEMA)
    loaded["languages"] = [
        item for item in languages
        if not (isinstance(item, dict) and item.get("code") == code)
    ]
    return loaded


def _remove_tree(path: Path) -> None:
    import shutil

    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def _merge_registry(root: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    path = root / "registry.json"
    raw: dict[str, Any] = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                raw = loaded
        except ValueError:
            raw = {}
    languages = raw.get("languages")
    if not isinstance(languages, list):
        languages = []
    entry = {
        "code": manifest["code"],
        "nativeName": manifest["nativeName"],
        "englishName": manifest["englishName"],
        "shortName": manifest["shortName"],
        "dir": manifest["dir"],
        "fallback": manifest.get("fallback"),
        "aliases": manifest.get("aliases") or [],
        "status": manifest.get("status") or "stable",
        "version": manifest.get("version"),
    }
    merged = [item for item in languages
              if not (isinstance(item, dict)
                      and item.get("code") == entry["code"])]
    merged.append(entry)
    raw["schema"] = raw.get("schema", SCHEMA)
    raw["languages"] = merged
    return raw


def _atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)
