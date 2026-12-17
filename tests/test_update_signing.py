"""更新清单 Ed25519 签名：正常验签、篡改、错钥与缺签名。"""
from __future__ import annotations

import json

import pytest

from infrastructure import update_signing as us


@pytest.fixture
def keys(tmp_path):
    private = tmp_path / "private.pem"
    public = tmp_path / "public.pem"
    key_id = us.generate_keypair(private, public)
    return private, public, key_id


def _manifest():
    return {"version": "1.2.0", "notes": "test",
            "platforms": {"windows-x64": {"url": "https://example.com/a.exe",
                                          "sha256": "a" * 64, "size": 1}}}


def test_sign_and_verify(keys):
    private, public, key_id = keys
    signed = us.sign_manifest(_manifest(), private)
    assert signed["signature"]["key_id"] == key_id
    assert us.verify_manifest(signed, public) == key_id


def test_tampered_manifest_is_rejected(keys):
    private, public, _ = keys
    signed = us.sign_manifest(_manifest(), private)
    signed["notes"] = "被改过的说明"
    with pytest.raises(us.UpdateSignatureError, match="签名"):
        us.verify_manifest(signed, public)


def test_wrong_key_is_rejected(keys, tmp_path):
    private, _, _ = keys
    signed = us.sign_manifest(_manifest(), private)
    other_private = tmp_path / "other-private.pem"
    other_public = tmp_path / "other-public.pem"
    us.generate_keypair(other_private, other_public)
    with pytest.raises(us.UpdateSignatureError, match="不匹配"):
        us.verify_manifest(signed, other_public)


def test_unsigned_manifest_requires_signature(keys):
    _, public, _ = keys
    with pytest.raises(us.UpdateSignatureError, match="未签名"):
        us.verify_manifest(_manifest(), public, required=True)
    assert us.verify_manifest(_manifest(), public, required=False) == ""


def test_canonical_payload_ignores_field_order(keys):
    private, public, _ = keys
    manifest = _manifest()
    signed = us.sign_manifest(manifest, private)
    reordered = {key: signed[key] for key in reversed(list(signed))}
    assert json.dumps(reordered) != json.dumps(signed)
    assert us.verify_manifest(reordered, public)


def test_bad_algorithm_is_rejected(keys):
    private, public, _ = keys
    signed = us.sign_manifest(_manifest(), private)
    signed["signature"]["algorithm"] = "rsa"
    with pytest.raises(us.UpdateSignatureError, match="算法"):
        us.verify_manifest(signed, public)
