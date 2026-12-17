"""Authenticode 校验：未签名安装包必须被识别并拒绝。"""
from __future__ import annotations

import os

import pytest

from infrastructure.signature import (
    SignatureError,
    SignerIdentity,
    inspect_signer,
    publisher_matches,
    require_expected_signer,
    verify_authenticode,
)


@pytest.mark.skipif(os.name != "nt", reason="Authenticode 只在 Windows 可用")
def test_unsigned_exe_is_not_valid(tmp_path):
    fake = tmp_path / "unsigned.exe"
    fake.write_bytes(b"MZ" + b"\x00" * 512)
    info = verify_authenticode(fake)
    assert info.status == "NotSigned"
    assert not info.valid


def test_missing_exe_raises(tmp_path):
    if os.name != "nt":
        pytest.skip("Authenticode 只在 Windows 可用")
    with pytest.raises(SignatureError, match="不存在"):
        verify_authenticode(tmp_path / "missing.exe")


def test_publisher_match_is_case_and_space_insensitive():
    subject = "CN=Wanxiang OmniForm, O=Wanxiang, C=CN"
    assert publisher_matches(subject, "wanxiang omniform")
    assert publisher_matches(subject, "  CN=Wanxiang   OmniForm ")
    assert not publisher_matches(subject, "Other Publisher")


def test_require_expected_signer_checks_subject_and_thumbprint():
    identity = SignerIdentity(
        subject="CN=Wanxiang OmniForm, O=Wanxiang", thumbprint="A" * 40)
    require_expected_signer(identity, "Wanxiang OmniForm", "a" * 40)
    with pytest.raises(SignatureError, match="发布者"):
        require_expected_signer(identity, "Other Publisher", "")
    with pytest.raises(SignatureError, match="指纹"):
        require_expected_signer(identity, "", "B" * 40)


@pytest.mark.skipif(os.name != "nt", reason="Authenticode 只在 Windows 可用")
def test_inspect_unsigned_exe_returns_empty_identity(tmp_path):
    fake = tmp_path / "unsigned.exe"
    fake.write_bytes(b"MZ" + b"\x00" * 512)
    identity = inspect_signer(fake)
    assert identity.subject == "" and identity.thumbprint == ""
