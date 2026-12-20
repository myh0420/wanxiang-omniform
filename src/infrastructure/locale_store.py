"""在线语言包目录、下载、签名校验与批量更新。

安全边界：
- 远程目录与安装包只走 HTTPS；仅回环地址允许 HTTP，方便本地测试。
- 目录文件、安装包和单文件都有体积上限，响应超限立即中止。
- 目录里的 sha256 是必填项；签名是可选但会被强制校验（配置了公钥时）。
- 安装包解压与写入仍交给 `locale_packs`，这里不执行任何包内内容。
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from infrastructure.locale_packs import (
    MAX_PACK_BYTES,
    LocalePackError,
    install_pack,
    verify_pack,
)
from infrastructure.locales import CODE_RE, LocaleService

LOGGER = logging.getLogger(__name__)

MAX_CATALOG_BYTES = 1024 * 1024
MAX_CATALOG_ENTRIES = 200
VERSION_RE = re.compile(
    r"^(\d{1,5})\.(\d{1,5})\.(\d{1,5})"
    r"(?:-([0-9A-Za-z.-]{1,40}))?(?:\+[0-9A-Za-z.-]{1,40})?$")
LOOPBACK = {"127.0.0.1", "::1", "localhost"}
USER_AGENT = "OmniForm-locale-store/1"


class LocaleStoreError(LocalePackError):
    """在线语言包操作失败；code 用于后端本地化。"""

    def __init__(self, code: str, detail: str = "",
                 params: dict[str, Any] | None = None) -> None:
        self.code = code
        self.params = params or {}
        if detail and "detail" not in self.params:
            self.params["detail"] = detail
        super().__init__(detail or code)


def _is_loopback(host: str | None) -> bool:
    return (host or "").strip().lower() in LOOPBACK


def check_url(url: str) -> str:
    """只接受 HTTPS 或无凭据的回环 HTTP 地址。"""
    raw = str(url or "").strip()
    if not raw or len(raw) > 2048:
        raise LocaleStoreError("locale.url_invalid", "地址为空或过长")
    parsed = urllib.parse.urlparse(raw)
    if parsed.scheme not in ("https", "http"):
        raise LocaleStoreError("locale.url_invalid", "只支持 http/https 地址")
    if parsed.username or parsed.password:
        raise LocaleStoreError("locale.url_invalid", "地址不能包含用户名或密码")
    if not parsed.hostname:
        raise LocaleStoreError("locale.url_invalid", "地址缺少主机名")
    if parsed.scheme == "http" and not _is_loopback(parsed.hostname):
        raise LocaleStoreError("locale.url_insecure", "远程语言包必须使用 HTTPS")
    return raw


def fetch_bytes(url: str, *, max_bytes: int, timeout: float = 15.0,
                error_code: str = "locale.download_failed") -> bytes:
    """下载有上限的字节流；重定向后也会复查协议与体积。"""
    target = check_url(url)
    request = urllib.request.Request(
        target, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            final = check_url(response.geturl() or target)
            declared = response.headers.get("Content-Length")
            if declared:
                try:
                    if int(declared) > max_bytes:
                        raise LocaleStoreError(
                            error_code, "响应超过体积上限")
                except ValueError:
                    pass
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = response.read(64 * 1024)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise LocaleStoreError(error_code, "响应超过体积上限")
                chunks.append(chunk)
    except LocaleStoreError:
        raise
    except (urllib.error.URLError, urllib.error.HTTPError, OSError,
            ValueError) as exc:
        raise LocaleStoreError(error_code, str(exc)) from exc
    LOGGER.debug("语言包资源已下载：%s（%s 字节）", final, total)
    return b"".join(chunks)


def _read_source(source: str, *, max_bytes: int) -> tuple[bytes, str]:
    raw = str(source or "").strip()
    if raw.startswith(("http://", "https://")):
        return fetch_bytes(raw, max_bytes=max_bytes), raw
    path = Path(raw).expanduser()
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise LocaleStoreError("locale.catalog_too_large", "目录文件过大")
        return path.read_bytes(), path.as_uri()
    except LocaleStoreError:
        raise
    except OSError as exc:
        raise LocaleStoreError("locale.catalog_fetch_failed", str(exc)) from exc


def _clean_version(value: object) -> str | None:
    text = str(value or "").strip()
    return text if VERSION_RE.match(text) else None


def version_key(value: str | None) -> tuple:
    """SemVer 排序键；非法版本视为最低，不参与“降级”。"""
    match = VERSION_RE.match(str(value or "").strip())
    if not match:
        return (0, 0, 0, 0, ())
    major, minor, patch, pre = match.groups()
    if not pre:
        return (int(major), int(minor), int(patch), 1, ())
    parts = []
    for part in pre.split("."):
        parts.append((0, int(part)) if part.isdigit() else (1, part.lower()))
    return (int(major), int(minor), int(patch), 0, tuple(parts))


def compare_versions(left: str | None, right: str | None) -> int:
    a, b = version_key(left), version_key(right)
    return (a > b) - (a < b)


def _signature(value: object) -> dict[str, str] | None:
    if value is None:
        return None
    if not isinstance(value, dict):
        raise LocaleStoreError("locale.catalog_invalid", "签名格式不合法")
    key_id = str(value.get("keyId") or "").strip()
    raw = str(value.get("value") or "").strip()
    if not key_id or len(key_id) > 64 or not raw or len(raw) > 512:
        raise LocaleStoreError("locale.catalog_invalid", "签名字段不完整")
    try:
        decoded = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LocaleStoreError(
            "locale.catalog_invalid", "签名不是合法 base64") from exc
    if len(decoded) != 64:
        raise LocaleStoreError("locale.catalog_invalid", "签名长度不正确")
    return {"keyId": key_id, "value": raw}


def parse_catalog(data: bytes, base_url: str = "") -> dict[str, Any]:
    """解析目录并归一化相对下载地址。"""
    try:
        raw = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError) as exc:
        raise LocaleStoreError("locale.catalog_invalid", str(exc)) from exc
    if not isinstance(raw, dict) or raw.get("schema") != 1:
        raise LocaleStoreError("locale.catalog_invalid", "目录版本不支持")
    items = raw.get("locales")
    if not isinstance(items, list) or len(items) > MAX_CATALOG_ENTRIES:
        raise LocaleStoreError(
            "locale.catalog_invalid", "locales 必须是数量受限的数组")
    entries: list[dict[str, Any]] = []
    seen: set[str] = set()
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            raise LocaleStoreError("locale.catalog_invalid",
                                   f"第 {index + 1} 项不是对象")
        code = str(item.get("code") or "").strip()
        if not CODE_RE.match(code):
            raise LocaleStoreError("locale.catalog_invalid",
                                   f"第 {index + 1} 项语言代码不合法")
        if code in seen:
            raise LocaleStoreError("locale.catalog_invalid", f"{code} 重复")
        seen.add(code)
        version = _clean_version(item.get("version"))
        if not version:
            raise LocaleStoreError("locale.catalog_invalid",
                                   f"{code} 的版本号不是 SemVer")
        digest = str(item.get("sha256") or "").strip().lower()
        if not re.fullmatch(r"[0-9a-f]{64}", digest):
            raise LocaleStoreError("locale.catalog_invalid",
                                   f"{code} 缺少合法 sha256")
        url = str(item.get("url") or "").strip()
        if not url:
            raise LocaleStoreError("locale.catalog_invalid",
                                   f"{code} 缺少下载地址")
        url = urllib.parse.urljoin(base_url, url)
        size = item.get("size")
        if size not in (None, ""):
            try:
                size = int(size)
            except (TypeError, ValueError) as exc:
                raise LocaleStoreError(
                    "locale.catalog_invalid", f"{code} 的 size 不合法") from exc
            if size <= 0 or size > MAX_PACK_BYTES:
                raise LocaleStoreError(
                    "locale.catalog_invalid", f"{code} 的 size 超出范围")
        else:
            size = None
        entries.append({
            "code": code,
            "version": version,
            "url": url,
            "sha256": digest,
            "size": size,
            "signature": _signature(item.get("signature")),
            "nativeName": str(item.get("nativeName") or code)[:80],
            "englishName": str(item.get("englishName") or code)[:80],
            "notes": str(item.get("notes") or "")[:300],
        })
    return {
        "schema": 1,
        "name": str(raw.get("name") or "")[:80],
        "updated": str(raw.get("updated") or "")[:40],
        "requireSignature": raw.get("requireSignature") is True,
        "locales": entries,
    }


def load_catalog(source: str, *, timeout: float = 15.0) -> dict[str, Any]:
    data, base = _read_source(source, max_bytes=MAX_CATALOG_BYTES)
    return parse_catalog(data, base)


def load_trusted_keys(*paths: Path) -> dict[str, bytes]:
    """合并内置与外部可信公钥；同 id 后者覆盖前者，坏条目跳过。"""
    merged: dict[str, bytes] = {}
    for path in paths:
        if not path or not path.is_file():
            continue
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            LOGGER.warning("可信公钥读取失败 %s: %s", path, exc)
            continue
        items = raw.get("keys") if isinstance(raw, dict) else None
        if not isinstance(items, list):
            continue
        for item in items:
            if not isinstance(item, dict):
                continue
            key_id = str(item.get("id") or "").strip()
            public = str(item.get("publicKey") or "").strip()
            if not key_id or len(key_id) > 64 or not public:
                continue
            if str(item.get("algorithm") or "ed25519").lower() != "ed25519":
                continue
            try:
                decoded = base64.b64decode(public, validate=True)
            except (binascii.Error, ValueError):
                LOGGER.warning("可信公钥不是合法 base64：%s", key_id)
                continue
            if len(decoded) != 32:
                LOGGER.warning("可信公钥长度不是 32 字节：%s", key_id)
                continue
            merged[key_id] = decoded
    return merged


def _ed25519_public(raw: bytes):
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PublicKey,
        )
    except ImportError as exc:  # pragma: no cover - 依赖存在时不会触发
        raise LocaleStoreError("locale.signature_unsupported",
                               "缺少 cryptography，无法校验签名") from exc
    try:
        return Ed25519PublicKey.from_public_bytes(raw)
    except ValueError as exc:
        raise LocaleStoreError("locale.signature_invalid", str(exc)) from exc


def verify_signature(data: bytes, signature: dict[str, str] | None,
                     trusted: dict[str, bytes], *,
                     required: bool = False) -> str | None:
    """校验分离签名，返回 keyId；未签名且非必需时返回 None。"""
    if not signature:
        if required:
            raise LocaleStoreError("locale.signature_required")
        return None
    key_id = signature["keyId"]
    raw_key = trusted.get(key_id)
    if raw_key is None:
        raise LocaleStoreError(
            "locale.signature_key_unknown", key_id, {"keyId": key_id})
    try:
        decoded = base64.b64decode(signature["value"], validate=True)
        _ed25519_public(raw_key).verify(decoded, data)
    except LocaleStoreError:
        raise
    except (binascii.Error, ValueError, Exception) as exc:  # noqa: BLE001
        raise LocaleStoreError(
            "locale.signature_invalid", str(exc), {"keyId": key_id}) from exc
    return key_id


def generate_keypair() -> tuple[str, str]:
    """生成 Ed25519 私钥/公钥，返回 base64(raw) 字符串。"""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
    except ImportError as exc:  # pragma: no cover
        raise LocaleStoreError("locale.signature_unsupported",
                               "缺少 cryptography，无法生成密钥") from exc
    key = Ed25519PrivateKey.generate()
    private = key.private_bytes(
        serialization.Encoding.Raw, serialization.PrivateFormat.Raw,
        serialization.NoEncryption())
    public = key.public_key().public_bytes(
        serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return (base64.b64encode(private).decode("ascii"),
            base64.b64encode(public).decode("ascii"))


def public_from_private(private_b64: str) -> str:
    """从 Ed25519 私钥推导公钥，返回 base64(raw)；发布工具用。"""
    try:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
        raw = base64.b64decode(private_b64, validate=True)
        key = Ed25519PrivateKey.from_private_bytes(raw)
        public = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    except (ImportError, binascii.Error, ValueError) as exc:
        raise LocaleStoreError("locale.signature_invalid",
                               f"私钥不可用：{exc}") from exc
    return base64.b64encode(public).decode("ascii")


def sign_data(data: bytes, private_b64: str) -> dict[str, str]:
    try:
        from cryptography.hazmat.primitives.asymmetric.ed25519 import (
            Ed25519PrivateKey,
        )
        raw = base64.b64decode(private_b64, validate=True)
        key = Ed25519PrivateKey.from_private_bytes(raw)
        signature = key.sign(data)
    except (ImportError, binascii.Error, ValueError) as exc:
        raise LocaleStoreError("locale.signature_invalid",
                               f"私钥不可用：{exc}") from exc
    return {"value": base64.b64encode(signature).decode("ascii")}


def public_key_record(key_id: str, public_b64: str) -> dict[str, str]:
    return {"id": key_id, "algorithm": "ed25519", "publicKey": public_b64}


def _verify_download(entry: dict[str, Any], data: bytes,
                     trusted: dict[str, bytes], require: bool) -> str | None:
    if entry.get("size") and len(data) != entry["size"]:
        raise LocaleStoreError(
            "locale.pack_size_mismatch",
            f"期望 {entry['size']} 字节，实际 {len(data)} 字节")
    digest = hashlib.sha256(data).hexdigest()
    if digest != entry["sha256"]:
        raise LocaleStoreError(
            "locale.pack_hash_mismatch", "SHA-256 不匹配")
    return verify_signature(data, entry.get("signature"), trusted,
                            required=require)


def download_entry(entry: dict[str, Any], *, trusted: dict[str, bytes] | None = None,
                   require_signature: bool = False,
                   timeout: float = 20.0) -> tuple[bytes, dict[str, Any], str | None]:
    """下载、校验并解析一个目录条目；返回原始字节、包内容和签名 keyId。"""
    data = fetch_bytes(entry["url"], max_bytes=MAX_PACK_BYTES, timeout=timeout,
                       error_code="locale.pack_download_failed")
    key_id = _verify_download(entry, data, trusted or {},
                              require_signature)
    pack = verify_pack(data)
    manifest = pack["manifest"]
    if manifest.get("code") != entry["code"]:
        raise LocaleStoreError("locale.pack_code_mismatch", "包内语言代码不一致")
    if str(manifest.get("version") or "") != entry["version"]:
        raise LocaleStoreError("locale.pack_version_mismatch", "包内版本与目录不一致")
    return data, pack, key_id


def install_entry(entry: dict[str, Any], external_root: Path, *,
                  trusted: dict[str, bytes] | None = None,
                  require_signature: bool = False,
                  force: bool = False, timeout: float = 20.0,
                  builtin_root: Path | None = None) -> dict[str, Any]:
    """下载并安装目录条目；先校验，后落盘。"""
    if (builtin_root is not None
            and is_builtin(entry["code"], builtin_root)
            and not is_external(entry["code"], external_root)):
        raise LocaleStoreError("locale.builtin_readonly", entry["code"],
                               {"code": entry["code"]})
    data, pack, key_id = download_entry(
        entry, trusted=trusted, require_signature=require_signature,
        timeout=timeout)
    result = install_pack(data, external_root, force=force)
    result.update({
        "signed": bool(key_id),
        "key_id": key_id,
        "ui": len(pack["ui"]),
        "messages": len(pack["messages"]),
    })
    return result


def is_external(code: str, external_root: Path) -> bool:
    return (Path(external_root) / code / "ui.json").is_file()


def is_builtin(code: str, builtin_root: Path) -> bool:
    return (Path(builtin_root) / code / "ui.json").is_file()


def entry_status(entry: dict[str, Any], service: LocaleService,
                 external_root: Path, builtin_root: Path,
                 trusted: dict[str, bytes] | None = None) -> dict[str, Any]:
    code = entry["code"]
    info = service.get(code)
    external = is_external(code, external_root)
    builtin = is_builtin(code, builtin_root)
    current = info.version if info else None
    update = external and compare_versions(entry["version"], current) > 0
    signature = entry.get("signature")
    key_id = signature["keyId"] if signature else None
    return {
        "code": code,
        "nativeName": entry.get("nativeName") or (info.native_name if info else code),
        "englishName": entry.get("englishName") or (info.english_name if info else code),
        "version": entry["version"],
        "currentVersion": current,
        "size": entry.get("size"),
        "notes": entry.get("notes") or "",
        "installed": bool(info),
        "external": external,
        "builtin": builtin,
        "updateAvailable": bool(update),
        "signed": bool(signature),
        "keyId": key_id,
        "keyTrusted": bool(key_id and trusted and key_id in trusted),
        "canUninstall": external,
    }


def catalog_status(catalog: dict[str, Any], service: LocaleService,
                   external_root: Path, builtin_root: Path,
                   trusted: dict[str, bytes] | None = None) -> list[dict[str, Any]]:
    return [entry_status(entry, service, external_root, builtin_root, trusted)
            for entry in catalog["locales"]]


def update_entries(catalog: dict[str, Any], service: LocaleService,
                   external_root: Path) -> list[dict[str, Any]]:
    """只更新已安装的外部语言包，不把内置语言强行覆盖成外部包。"""
    updates = []
    for entry in catalog["locales"]:
        code = entry["code"]
        if not is_external(code, external_root):
            continue
        info = service.get(code)
        current = info.version if info else None
        if compare_versions(entry["version"], current) > 0:
            updates.append(entry)
    return updates


def apply_updates(catalog: dict[str, Any], service: LocaleService,
                  external_root: Path, *,
                  trusted: dict[str, bytes] | None = None,
                  require_signature: bool = False,
                  timeout: float = 20.0) -> dict[str, Any]:
    """批量更新；单个失败不阻断其他语言。"""
    results = []
    for entry in update_entries(catalog, service, external_root):
        try:
            installed = install_entry(
                entry, external_root, trusted=trusted,
                require_signature=require_signature, force=True,
                timeout=timeout)
            results.append({"code": entry["code"], "ok": True,
                            "version": installed.get("version")})
        except (LocalePackError, OSError) as exc:
            results.append({
                "code": entry["code"],
                "ok": False,
                "error": str(exc),
                "error_code": getattr(exc, "code", "locale.update_failed"),
            })
    if any(item["ok"] for item in results):
        service.reload()
    return {"updated": sum(1 for item in results if item["ok"]),
            "failed": sum(1 for item in results if not item["ok"]),
            "results": results}
