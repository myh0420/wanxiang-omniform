"""语言包发布流水线：打包、签名、生成目录与可信公钥。

设计约束：
- 只写目标发布目录，不碰内置 `locales/` 和用户 `data/locales/`。
- 私钥只从调用方传入，不落盘、不写日志。
- 目录里的下载地址可以是相对文件名（由 `--base-url` 决定），
  但 `load_catalog()` 对本地文件会解析成 `file://`，安装器只接受
  http/https；本地闭环必须用回环 HTTP 服务器或真实 HTTPS。
"""
from __future__ import annotations

import hashlib
import json
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote, urljoin

from infrastructure.locale_packs import build_pack, verify_pack
from infrastructure.locale_store import (
    LocaleStoreError,
    public_from_private,
    public_key_record,
    sign_data,
)
from infrastructure.locales import LocaleService

VERSION_RE = re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+(?:[-+][0-9A-Za-z.-]+)?$")


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def release_locales(
    out: Path,
    service: LocaleService,
    codes: list[str],
    *,
    version: str = "1.0.0",
    key_id: str,
    private_key: str,
    base_url: str = "",
    author: str = "",
    name: str = "OmniForm 官方语言包目录",
    require_signature: bool = True,
) -> dict[str, Any]:
    """发布一组语言包，返回目录、签名与文件清单。

    `codes` 必须能在 `service` 里找到；通常传外部语言（如 qps）。
    同 code 之前发布过的包不会被清理，方便多版本目录共存。
    """
    if not VERSION_RE.match(str(version or "").strip()):
        raise ValueError(f"版本号不是 SemVer：{version}")
    key_id = str(key_id or "").strip()
    if not key_id or len(key_id) > 64:
        raise ValueError("key_id 不能为空且最长 64 字符")
    if not codes:
        raise ValueError("至少给出一个语言代码")
    private_key = str(private_key or "").strip()
    if not private_key:
        raise ValueError("缺少私钥")
    public_key = public_from_private(private_key)

    root = Path(out)
    root.mkdir(parents=True, exist_ok=True)
    entries: list[dict[str, Any]] = []
    files: list[dict[str, Any]] = []
    for raw_code in codes:
        code = service.normalize(raw_code)
        info = service.get(code) if code else None
        if code is None or info is None:
            raise ValueError(f"未注册语言：{raw_code}")
        if (Path(service.builtin_root) / code).is_dir():
            raise ValueError(f"内置语言不能发布到远程目录：{code}")
        ui = service.ui(code)
        messages = service.messages(code)
        if not ui or not messages:
            raise ValueError(f"{code} 的 ui/messages 为空，拒绝发布")
        pack = build_pack(
            code, ui, messages, info.as_dict(),
            version=version, author=author)
        verify_pack(pack, service)
        signature = {"keyId": key_id, **sign_data(pack, private_key)}
        filename = f"{code}-{version}.omniform-locale.zip"
        target = root / filename
        target.write_bytes(pack)
        digest = hashlib.sha256(pack).hexdigest()
        url = (urljoin(base_url.rstrip("/") + "/", quote(filename))
               if base_url else filename)
        entries.append({
            "code": code,
            "version": version,
            "url": url,
            "sha256": digest,
            "size": len(pack),
            "signature": signature,
            "nativeName": info.native_name,
            "englishName": info.english_name,
            "notes": f"{info.english_name} {version}",
        })
        files.append({
            "code": code,
            "file": str(target),
            "bytes": len(pack),
            "sha256": digest,
        })

    catalog = {
        "schema": 1,
        "name": name,
        "updated": time.strftime("%Y-%m-%d"),
        "requireSignature": bool(require_signature),
        "locales": entries,
    }
    trusted = {
        "schema": 1,
        "keys": [public_key_record(key_id, public_key)],
    }
    catalog_path = root / "catalog.json"
    keys_path = root / "trusted_keys.json"
    _write_json(catalog_path, catalog)
    _write_json(keys_path, trusted)
    return {
        "catalog": str(catalog_path),
        "trusted_keys": str(keys_path),
        "entries": entries,
        "files": files,
        "key_id": key_id,
    }


def load_private_key(path: Path) -> str:
    """读取 base64 私钥文件，去掉首尾空白。"""
    try:
        value = Path(path).read_text(encoding="ascii").strip()
    except OSError as exc:
        raise LocaleStoreError("locale.signature_invalid",
                               f"私钥读取失败：{exc}") from exc
    if not value:
        raise LocaleStoreError("locale.signature_invalid", "私钥文件为空")
    return value
