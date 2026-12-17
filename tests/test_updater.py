"""更新清单校验与安装包下载：本地回环 HTTP 实测，不连外网。"""
from __future__ import annotations

import hashlib
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import pytest

from infrastructure import updater
from infrastructure.updater import (
    UpdateError, check_update, download_update, is_installed_build,
    make_manifest, spawn_update_helper, version_key,
)


@pytest.fixture
def update_server(tmp_path):
    root = tmp_path / "served"
    root.mkdir()

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(root), **kwargs)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        yield root, f"http://127.0.0.1:{srv.server_address[1]}/"
    finally:
        srv.shutdown()
        srv.server_close()


def _publish(root, base_url, version="1.2.0", content=b"installer-bytes"):
    installer = root / f"OmniForm-Setup-{version}.exe"
    installer.write_bytes(content)
    manifest = make_manifest(version, installer, base_url, notes="修复若干问题")
    (root / "update.json").write_text(json.dumps(manifest), encoding="utf-8")
    return installer, manifest


def test_version_key_orders_numeric_parts():
    assert version_key("1.10") > version_key("1.9")
    assert version_key("v1.0.0.1") > version_key("1.0.0")
    with pytest.raises(UpdateError):
        version_key("1.2.0-beta")


def test_check_update_finds_newer_build(update_server):
    root, base_url = update_server
    _publish(root, base_url)
    url = base_url + "update.json"

    info = check_update(url, "1.0.0")
    assert info.available and info.latest_version == "1.2.0"
    assert info.sha256 == hashlib.sha256(b"installer-bytes").hexdigest()
    assert info.size == len(b"installer-bytes")
    assert info.notes == "修复若干问题"

    assert not check_update(url, "1.2.0").available


def test_check_update_rejects_plain_http_remote():
    with pytest.raises(UpdateError, match="HTTPS"):
        check_update("http://example.com/update.json", "1.0.0")


def test_check_update_rejects_unknown_platform(update_server):
    root, base_url = update_server
    _publish(root, base_url)
    with pytest.raises(UpdateError, match="平台"):
        check_update(base_url + "update.json", "1.0.0", platform="macos-arm64")


def test_download_verifies_and_reuses_existing_file(update_server, tmp_path):
    root, base_url = update_server
    _publish(root, base_url)
    info = check_update(base_url + "update.json", "1.0.0")

    dest = tmp_path / "downloads"
    first = download_update(info, dest)
    assert first.read_bytes() == b"installer-bytes"

    mtime = first.stat().st_mtime_ns
    second = download_update(info, dest)
    assert second == first and second.stat().st_mtime_ns == mtime


def test_download_rejects_tampered_hash_and_leaves_no_partial(update_server, tmp_path):
    root, base_url = update_server
    _publish(root, base_url)
    info = check_update(base_url + "update.json", "1.0.0")
    tampered = type(info)(**{**info.__dict__, "sha256": "0" * 64})

    with pytest.raises(UpdateError, match="SHA-256"):
        download_update(tampered, tmp_path / "downloads")

    dest = tmp_path / "downloads"
    assert not (dest / "OmniForm-Setup-1.2.0.exe").exists()
    assert not list(dest.glob("*.part"))


def test_download_rejects_declared_size_mismatch(update_server, tmp_path):
    root, base_url = update_server
    _publish(root, base_url)
    info = check_update(base_url + "update.json", "1.0.0")
    too_small = type(info)(**{**info.__dict__, "size": 1})

    with pytest.raises(UpdateError, match="大小"):
        download_update(too_small, tmp_path / "downloads")


def test_manifest_carries_signer_thumbprint(update_server):
    root, base_url = update_server
    installer = root / "OmniForm-Setup-1.2.0.exe"
    installer.write_bytes(b"installer-bytes")
    thumb = "A" * 40
    manifest = make_manifest("1.2.0", installer, base_url,
                             signer_thumbprint=thumb)
    assert manifest["platforms"]["windows-x64"]["signer_thumbprint"] == thumb
    (root / "update.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert check_update(base_url + "update.json", "1.0.0").signer_thumbprint == thumb


def test_manifest_rejects_bad_signer_thumbprint(update_server):
    root, base_url = update_server
    installer = root / "OmniForm-Setup-1.2.0.exe"
    installer.write_bytes(b"installer-bytes")
    with pytest.raises(UpdateError, match="指纹"):
        make_manifest("1.2.0", installer, base_url, signer_thumbprint="xyz")


def test_is_installed_build_requires_uninstaller(tmp_path):
    exe = tmp_path / "OmniForm.exe"
    exe.write_bytes(b"exe")
    assert not is_installed_build(exe, frozen=True)
    (tmp_path / "unins000.exe").write_bytes(b"unins")
    assert is_installed_build(exe, frozen=True)
    assert not is_installed_build(exe, frozen=False)


def test_spawn_update_helper_writes_wait_install_restart(tmp_path, monkeypatch):
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    app = tmp_path / "OmniForm.exe"
    installer.write_bytes(b"installer")
    app.write_bytes(b"app")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))

    script = spawn_update_helper(installer, app, ["--web", "--port", "8786"], 1234)
    try:
        text = script.read_text(encoding="utf-8-sig")
        assert "while (Get-Process -Id $parentPid" in text
        assert "'/VERYSILENT', '/NORESTART', '/CLOSEAPPLICATIONS'" in text
        assert '"--web", "--port", "8786"' in text
        assert str(app).replace("'", "''") in text
        assert calls
    finally:
        script.unlink(missing_ok=True)
