"""Authenticode 校验：未签名安装包必须被识别并拒绝。"""
from __future__ import annotations

import os

import pytest

from infrastructure.signature import SignatureError, verify_authenticode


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
