"""更新清单的 Ed25519 签名与校验。

设计边界：
- 签名对象是“去掉 signature 字段后的规范化 JSON”，字段顺序不影响验签；
- 公钥随程序分发，私钥只留在发布机/CI Secret，不进入仓库；
- 签名只证明“这份清单来自持有私钥的人”，安装包本身仍需 Authenticode；
- 本机回环 HTTP 的离线测试允许 unsigned（见 updater.check_update），
  生产 HTTPS 默认强制签名。
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ed25519

from paths import RESOURCE_ROOT

ALGORITHM = "ed25519"
PUBLIC_KEY_ENV = "OMNIFORM_UPDATE_PUBLIC_KEY"
PRIVATE_KEY_ENV = "OMNIFORM_UPDATE_SIGNING_KEY"
PRIVATE_KEY_PASSWORD_ENV = "OMNIFORM_UPDATE_SIGNING_KEY_PASSWORD"
DEFAULT_PUBLIC_KEY = RESOURCE_ROOT / "resources" / "update-public-key.pem"
# 源码运行时 RESOURCE_ROOT 是项目根，公钥实际在 src/resources；打包后
# spec 会把它放到 _MEIPASS/resources，因此两个位置都检查。
SOURCE_PUBLIC_KEY = Path(__file__).resolve().parents[1] / "resources" / "update-public-key.pem"


class UpdateSignatureError(RuntimeError):
    """清单签名缺失、格式错误或验签失败；消息直接给用户看。"""


def canonical_payload(manifest: dict) -> bytes:
    """除 signature 外的规范化 JSON；发布与校验必须使用同一份字节。"""
    payload = {key: value for key, value in manifest.items() if key != "signature"}
    text = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return text.encode("utf-8")


def key_id_for(public_key: ed25519.Ed25519PublicKey) -> str:
    raw = public_key.public_bytes(serialization.Encoding.Raw,
                                  serialization.PublicFormat.Raw)
    return hashlib.sha256(raw).hexdigest()[:16].upper()


def load_public_key(value: str | Path | None = None) -> ed25519.Ed25519PublicKey | None:
    """按“PEM 文本 → 文件路径 → 内置公钥”的顺序读取；没有则返回 None。"""
    source = value if value is not None else os.environ.get(PUBLIC_KEY_ENV, "")
    source = str(source).strip()
    if source:
        if "BEGIN PUBLIC KEY" in source:
            raw = source.encode("utf-8")
        else:
            path = Path(source)
            if not path.is_file():
                raise UpdateSignatureError(f"更新公钥文件不存在：{path}")
            raw = path.read_bytes()
    elif DEFAULT_PUBLIC_KEY.is_file():
        raw = DEFAULT_PUBLIC_KEY.read_bytes()
    elif SOURCE_PUBLIC_KEY.is_file():
        raw = SOURCE_PUBLIC_KEY.read_bytes()
    else:
        return None
    try:
        key = serialization.load_pem_public_key(raw)
    except Exception as exc:
        raise UpdateSignatureError(f"更新公钥无法解析：{exc}") from exc
    if not isinstance(key, ed25519.Ed25519PublicKey):
        raise UpdateSignatureError("更新公钥必须是 Ed25519 公钥")
    return key


def load_private_key(value: str | Path | None = None,
                     password: bytes | None = None) -> ed25519.Ed25519PrivateKey:
    source = value if value is not None else os.environ.get(PRIVATE_KEY_ENV, "")
    source = str(source).strip()
    if not source:
        raise UpdateSignatureError(
            f"未配置清单签名私钥：请设置 {PRIVATE_KEY_ENV}，"
            "或给脚本传 --signing-key")
    if "BEGIN PRIVATE KEY" in source or "BEGIN ENCRYPTED PRIVATE KEY" in source:
        raw = source.encode("utf-8")
    else:
        path = Path(source)
        if not path.is_file():
            raise UpdateSignatureError(f"清单签名私钥不存在：{path}")
        raw = path.read_bytes()
    if password is None:
        password = os.environ.get(PRIVATE_KEY_PASSWORD_ENV, "").encode("utf-8") or None
    try:
        key = serialization.load_pem_private_key(raw, password=password)
    except Exception as exc:
        raise UpdateSignatureError(f"清单签名私钥无法读取：{exc}") from exc
    if not isinstance(key, ed25519.Ed25519PrivateKey):
        raise UpdateSignatureError("清单签名私钥必须是 Ed25519 私钥")
    return key


def sign_manifest(manifest: dict, private_key: str | Path | None = None,
                  password: bytes | None = None) -> dict:
    """返回带 signature 字段的新字典；不修改传入对象。"""
    key = load_private_key(private_key, password)
    public_key = key.public_key()
    signature = key.sign(canonical_payload(manifest))
    signed = dict(manifest)
    signed["signature"] = {
        "algorithm": ALGORITHM,
        "key_id": key_id_for(public_key),
        "value": base64.b64encode(signature).decode("ascii"),
    }
    return signed


def verify_manifest(manifest: dict, public_key: str | Path | None = None,
                    required: bool = True) -> str:
    """验签成功返回 key_id；required=False 时允许无签名清单。"""
    block = manifest.get("signature")
    if not isinstance(block, dict) or not block:
        if required:
            raise UpdateSignatureError("更新清单未签名，已拒绝使用")
        return ""
    algorithm = str(block.get("algorithm", "")).strip().lower()
    if algorithm != ALGORITHM:
        raise UpdateSignatureError(f"不支持的清单签名算法：{algorithm or '空'}")
    encoded = str(block.get("value", "")).strip()
    if not encoded:
        raise UpdateSignatureError("更新清单签名内容为空")
    try:
        signature = base64.b64decode(encoded, validate=True)
    except Exception as exc:
        raise UpdateSignatureError(f"更新清单签名不是合法 Base64：{exc}") from exc
    key = load_public_key(public_key)
    if key is None:
        raise UpdateSignatureError("程序没有内置更新公钥，无法校验清单签名")
    expected_id = key_id_for(key)
    actual_id = str(block.get("key_id", "")).strip().upper()
    if actual_id and actual_id != expected_id:
        raise UpdateSignatureError(
            f"更新清单签名密钥不匹配（清单 {actual_id}，程序 {expected_id}）")
    try:
        key.verify(signature, canonical_payload(manifest))
    except InvalidSignature as exc:
        raise UpdateSignatureError("更新清单签名校验失败，内容可能被篡改") from exc
    return expected_id


def generate_keypair(private_path: Path, public_path: Path,
                     password: bytes | None = None,
                     force: bool = False) -> str:
    """生成 Ed25519 密钥对；私钥写 PEM，公钥写 PEM。返回 key_id。"""
    private_path = Path(private_path)
    public_path = Path(public_path)
    if not force and (private_path.exists() or public_path.exists()):
        raise UpdateSignatureError("密钥文件已存在；确需轮换请加 --force")
    private_key = ed25519.Ed25519PrivateKey.generate()
    if password:
        encryption = serialization.BestAvailableEncryption(password)
    else:
        encryption = serialization.NoEncryption()
    private_bytes = private_key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=encryption,
    )
    public_bytes = private_key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    private_path.parent.mkdir(parents=True, exist_ok=True)
    public_path.parent.mkdir(parents=True, exist_ok=True)
    private_path.write_bytes(private_bytes)
    public_path.write_bytes(public_bytes)
    return key_id_for(private_key.public_key())
