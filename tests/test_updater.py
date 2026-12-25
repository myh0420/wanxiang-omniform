"""更新清单校验与安装包下载：本地回环 HTTP 实测，不连外网。"""
from __future__ import annotations

import hashlib
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from infrastructure import updater
from infrastructure.updater import (
    UpdateError,
    UpdateInfo,
    check_update,
    download_update,
    find_previous_installer,
    is_installed_build,
    make_manifest,
    read_update_status,
    spawn_update_helper,
    version_key,
)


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


def test_signed_manifest_is_verified_and_tamper_rejected(update_server, tmp_path,
                                                         monkeypatch):
    from infrastructure import update_signing as us

    root, base_url = update_server
    private = tmp_path / "private.pem"
    public = tmp_path / "public.pem"
    key_id = us.generate_keypair(private, public)
    monkeypatch.setenv("OMNIFORM_UPDATE_PUBLIC_KEY", str(public))
    installer = root / "OmniForm-Setup-1.2.0.exe"
    installer.write_bytes(b"installer-bytes")
    manifest = make_manifest("1.2.0", installer, base_url,
                             publisher="CN=Wanxiang OmniForm",
                             signer_thumbprint="A" * 40,
                             signing_key=private)
    url = base_url + "update.json"
    (root / "update.json").write_text(json.dumps(manifest), encoding="utf-8")

    info = check_update(url, "1.0.0")
    assert info.signed and info.signature_key_id == key_id
    assert info.publisher == "CN=Wanxiang OmniForm"

    manifest["notes"] = "篡改后的说明"
    (root / "update.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(UpdateError, match="签名"):
        check_update(url, "1.0.0")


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

    script = spawn_update_helper(installer, app, ["--web", "--port", "8786"], 1234,
                                 expected_sha256="A" * 64)
    try:
        text = script.read_text(encoding="utf-8-sig")
        assert "while (Get-Process -Id $parentPid" in text
        assert "'/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART'," in text
        assert "'/CURRENTUSER', '/SP-', '/CLOSEAPPLICATIONS'" in text
        assert "$proc.WaitForExit(300000)" in text
        assert "$started.HasExited" in text
        assert "$expectedSha256 = 'aaaaaaaa" in text
        assert "Get-FileHash" in text
        assert "omniform-setup-" in text
        assert "[string[]]$appArgs" in text
        assert "@('--web', '--port', '8786')" in text
        assert "ConvertFrom-Json" not in text
        assert "if ($null -ne $appArgs -and $appArgs.Count -gt 0) {" in text
        assert "DETACHED_PROCESS" not in text
        assert "CREATE_NO_WINDOW" not in text
        assert calls[0][1]["stdin"] is not None
        assert calls[0][1]["stdout"] is not None
        assert "@('--web', '--port', '8786')" in text
        assert str(app).replace("'", "''") in text
        assert calls
    finally:
        script.unlink(missing_ok=True)


def test_spawn_update_helper_writes_status_and_log_paths(tmp_path, monkeypatch):
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    app = tmp_path / "OmniForm.exe"
    installer.write_bytes(b"installer")
    app.write_bytes(b"app")
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: None)

    script = spawn_update_helper(installer, app, [], 1, version="1.2.0")
    try:
        text = script.read_text(encoding="utf-8-sig")
        assert "data\\updates" in text
        assert "data\\logs" in text
        assert "Write-Status 'installed'" in text
        assert "'1.2.0'" in text
        assert "ErrorActionPreference = 'Stop'" in text
        # 空参数必须落成真正的 @()，不能是 @('' | ConvertFrom-Json)（PS 5.1 会得到
        # 含一个空串的数组，-ArgumentList 直接抛错，安装成功也不重启）
        assert "[string[]]$appArgs = @()" in text
        assert "ConvertFrom-Json" not in text
    finally:
        script.unlink(missing_ok=True)


def test_read_update_status_and_previous_installer(tmp_path):
    status = updater.status_path(tmp_path)
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({
        "state": "failed", "version": "1.2.0", "message": "安装器退出码 5",
        "exit_code": 5, "updated_at": "2026-12-17T00:00:00Z",
    }), encoding="utf-8")
    data = read_update_status(tmp_path)
    assert data["state"] == "failed" and data["exit_code"] == 5

    for name in ("OmniForm-Setup-1.0.0.exe", "OmniForm-Setup-1.1.1.exe",
                 "OmniForm-Setup-1.2.0.exe", "OmniForm-Setup-bad.exe"):
        (tmp_path / name).write_bytes(b"x")
    assert find_previous_installer(tmp_path, "1.2.0").name == "OmniForm-Setup-1.1.1.exe"
    assert find_previous_installer(tmp_path, "1.0.0") is None


class _RangeHandler(BaseHTTPRequestHandler):
    payload = b"0123456789" * 1000

    def log_message(self, *args):
        pass

    def do_GET(self):
        header = self.headers.get("Range", "")
        if header.startswith("bytes="):
            start = int(header.split("=", 1)[1].split("-", 1)[0])
            body = self.payload[start:]
            self.send_response(206)
            self.send_header("Content-Range",
                             f"bytes {start}-{len(self.payload) - 1}/{len(self.payload)}")
        else:
            body = self.payload
            self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def test_download_resumes_from_part_file(tmp_path):
    payload = _RangeHandler.payload
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _RangeHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/installer.exe"
        info = UpdateInfo(
            current_version="1.0.0", latest_version="1.2.0", available=True,
            notes="", url=url, sha256=hashlib.sha256(payload).hexdigest(),
            size=len(payload), published_at="", platform="windows-x64",
        )
        dest = tmp_path / "downloads"
        dest.mkdir()
        (dest / "OmniForm-Setup-1.2.0.exe.part").write_bytes(payload[:1234])
        path = download_update(info, dest)
        assert path.read_bytes() == payload
        assert not (dest / "OmniForm-Setup-1.2.0.exe.part").exists()
    finally:
        srv.shutdown()
        srv.server_close()


class _TruncatedHandler(BaseHTTPRequestHandler):
    payload = b"x" * 10000

    def log_message(self, *args):
        pass

    def do_GET(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.payload)))
        self.end_headers()
        self.wfile.write(self.payload[:1000])
        self.wfile.flush()
        self.close_connection = True


def test_download_keeps_part_on_network_interruption(tmp_path):
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _TruncatedHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        payload = _TruncatedHandler.payload
        info = UpdateInfo(
            current_version="1.0.0", latest_version="1.2.0", available=True,
            notes="", url=f"http://127.0.0.1:{srv.server_address[1]}/x.exe",
            sha256=hashlib.sha256(payload).hexdigest(), size=len(payload),
            published_at="", platform="windows-x64",
        )
        dest = tmp_path / "downloads"
        with pytest.raises(UpdateError, match="断点"):
            download_update(info, dest)
        part = dest / "OmniForm-Setup-1.2.0.exe.part"
        assert part.is_file() and part.stat().st_size > 0
    finally:
        srv.shutdown()
        srv.server_close()


class _FakeResponse:
    def __init__(self, payload: bytes):
        self._payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, limit=-1):
        return self._payload if limit < 0 else self._payload[:limit]

    def geturl(self):
        return "https://api.github.com/fake"


def test_github_release_url_forms_resolve_to_api_asset(monkeypatch):
    requests: list[str] = []

    def fake_urlopen(req, timeout=0):
        requests.append(req.full_url)
        return _FakeResponse(json.dumps({
            "assets": [
                {"name": "update.json", "url": "https://api.github.com/assets/1"},
                {"name": "OmniForm-Setup-1.2.0.exe",
                 "url": "https://api.github.com/assets/2"},
            ]
        }).encode())

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    cases = [
        ("https://github.com/o/r/releases/latest/download/update.json",
         "https://api.github.com/assets/1"),
        ("https://github.com/o/r/releases/tag/v1.2.0/download/update.json",
         "https://api.github.com/assets/1"),
        ("https://github.com/o/r/releases/download/v1.2.0/"
         "OmniForm-Setup-1.2.0.exe",
         "https://api.github.com/assets/2"),
    ]
    for url, expected in cases:
        assert updater._github_release_asset_url(url, 5) == expected
    assert requests == [
        "https://api.github.com/repos/o/r/releases/latest",
        "https://api.github.com/repos/o/r/releases/tags/v1.2.0",
        "https://api.github.com/repos/o/r/releases/tags/v1.2.0",
    ]


def test_check_update_uses_github_api_when_web_url_fails(monkeypatch, tmp_path):
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    installer.write_bytes(b"x")
    manifest = make_manifest("1.2.0", installer, "https://example.com/")
    calls: list[str] = []
    accepts: list[str] = []

    def fake_urlopen(req, timeout=0):
        calls.append(req.full_url)
        accepts.append(req.get_header("Accept") or "")
        if req.full_url.endswith("/releases/latest"):
            return _FakeResponse(json.dumps({
                "assets": [{"name": "update.json",
                            "url": "https://api.github.com/assets/1"}]
            }).encode())
        if req.full_url == "https://api.github.com/assets/1":
            return _FakeResponse(json.dumps(manifest).encode())
        raise OSError("github.com 不可达")

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setenv("OMNIFORM_ALLOW_UNSIGNED_UPDATE", "1")
    info = check_update(
        "https://github.com/o/r/releases/latest/download/update.json",
        "1.1.0", timeout=5)
    assert info.latest_version == "1.2.0"
    assert calls == [
        "https://api.github.com/repos/o/r/releases/latest",
        "https://api.github.com/assets/1",
    ]
    # api 资产地址必须显式要二进制，否则 GitHub 回的是资产元数据 JSON
    assert accepts[1] == "application/octet-stream"


def test_installer_stream_asks_for_binary_not_asset_metadata(monkeypatch):
    """回归：走 api 资产地址时若不带 Accept: octet-stream，GitHub 回资产元数据 JSON，
    下载到的「安装包」只有几百字节，sha256 必然校验失败——国内的 github.com 不通时永远更不了。"""
    seen: dict[str, str] = {}

    def fake_urlopen(req, timeout=0):
        if req.full_url.endswith("/releases/latest"):
            return _FakeResponse(json.dumps({
                "assets": [{"name": "OmniForm-Setup-1.2.0.exe",
                            "url": "https://api.github.com/assets/9"}]
            }).encode())
        accept = req.get_header("Accept") or ""
        seen["accept"] = accept
        if accept == "application/octet-stream":
            return _FakeResponse(b"MZ-fake-installer")
        return _FakeResponse(json.dumps({"name": "OmniForm-Setup-1.2.0.exe",
                                         "size": 18}).encode())

    monkeypatch.setattr(updater.urllib.request, "urlopen", fake_urlopen)
    url = "https://github.com/o/r/releases/latest/download/OmniForm-Setup-1.2.0.exe"
    with updater._open_update_stream(url, {"User-Agent": "OmniForm-Updater/1.0"}, 5) as resp:
        head = resp.read(64)
    assert head.startswith(b"MZ")
    assert seen["accept"] == "application/octet-stream"


def test_platform_key_normalizes_arch_names():
    """清单键要收敛叫法：amd64 与 x86_64 都是 x64，别让同一台机器查两个键。"""
    assert updater.platform_key("AMD64", "win32") == "windows-x64"
    assert updater.platform_key("x86_64", "linux") == "linux-x64"
    assert updater.platform_key("aarch64", "linux") == "linux-arm64"
    assert updater.platform_key("arm64", "darwin") == "macos-arm64"
    assert updater.platform_key("mips", "freebsd13") == "freebsd13-mips"


def test_missing_platform_entry_asks_for_manual_download(update_server):
    """清单只有 windows-x64 时，Linux 端要给出「手动下载」，而不是一句校验失败。"""
    root, base = update_server
    _publish(root, base)
    with pytest.raises(UpdateError) as exc:
        check_update(base + "update.json", "1.0.0", platform="linux-x64")
    message = str(exc.value)
    assert "linux-x64" in message
    assert "手动下载" in message


def test_build_manifest_lists_every_platform_asset(update_server, tmp_path):
    """一个平台多个包：第一个是主下载，全部都进 assets，客户端都要读得回。"""
    root, base = update_server
    exe = tmp_path / "OmniForm-Setup-1.3.0.exe"
    exe.write_bytes(b"win")
    appimage = tmp_path / "OmniForm-1.3.0-linux-x86_64.AppImage"
    appimage.write_bytes(b"app")
    deb = tmp_path / "OmniForm-1.3.0-linux-amd64.deb"
    deb.write_bytes(b"deb")

    manifest = updater.build_manifest(
        "1.3.0", base,
        {"windows-x64": [exe], "linux-x64": [appimage, deb]})
    assert set(manifest["platforms"]) == {"windows-x64", "linux-x64"}
    linux = manifest["platforms"]["linux-x64"]
    assert linux["url"].endswith("AppImage")
    assert [a["name"] for a in linux["assets"]] == [appimage.name, deb.name]
    assert linux["sha256"] == hashlib.sha256(b"app").hexdigest()

    (root / "update.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    info = check_update(base + "update.json", "1.0.0", platform="linux-x64")
    assert info.available is True
    assert [a.name for a in info.assets] == [appimage.name, deb.name]
    assert info.assets[1].sha256 == hashlib.sha256(b"deb").hexdigest()
    assert info.assets[1].size == 3


def test_asset_with_bad_digest_is_rejected(update_server):
    """清单是签过名的，assets 里的坏 sha256 必须报错，不能发给用户。"""
    root, base = update_server
    manifest = {
        "version": "1.3.0",
        "platforms": {"linux-x64": {
            "url": base + "a.deb", "sha256": "0" * 64, "size": 1,
            "assets": [{"name": "a.deb", "url": base + "a.deb",
                        "sha256": "not-a-digest", "size": 1}]}},
    }
    (root / "update.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    with pytest.raises(UpdateError) as exc:
        check_update(base + "update.json", "1.0.0", platform="linux-x64")
    assert "sha256" in str(exc.value)


def test_duplicate_asset_name_is_rejected(update_server):
    """同平台两个文件同名时，下载地址无法区分，直接报错。"""
    root, base = update_server
    manifest = {
        "version": "1.3.0",
        "platforms": {"linux-x64": {
            "url": base + "a.tar.gz", "sha256": "0" * 64, "size": 1,
            "assets": [
                {"name": "a.tar.gz", "url": base + "a.tar.gz",
                 "sha256": "0" * 64, "size": 1},
                {"name": "a.tar.gz", "url": base + "b.tar.gz",
                 "sha256": "1" * 64, "size": 1},
            ]}},
    }
    (root / "update.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    with pytest.raises(UpdateError) as exc:
        check_update(base + "update.json", "1.0.0", platform="linux-x64")
    assert "重复" in str(exc.value)


def test_asset_name_with_path_separator_is_rejected(update_server):
    """清单里的文件名带路径分隔符时，在解析阶段就拒绝（不能等到落盘）。"""
    root, base = update_server
    manifest = {
        "version": "1.3.0",
        "platforms": {"linux-x64": {
            "url": base + "a.deb", "sha256": "0" * 64, "size": 1,
            "assets": [{"name": "../evil.deb", "url": base + "a.deb",
                        "sha256": "0" * 64, "size": 1}]}},
    }
    (root / "update.json").write_text(
        json.dumps(manifest), encoding="utf-8")
    with pytest.raises(UpdateError) as exc:
        check_update(base + "update.json", "1.0.0", platform="linux-x64")
    assert "不安全" in str(exc.value)


def _make_bundle(tmp_path):
    """造一个 .app 结构：OmniForm.app/Contents/MacOS/OmniForm。"""
    macos = tmp_path / "OmniForm.app" / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    exe = macos / "OmniForm"
    exe.write_bytes(b"exe")
    return exe


def test_macos_bundle_counts_as_installed_build(tmp_path, monkeypatch):
    exe = _make_bundle(tmp_path)
    assert updater.app_bundle_path(exe) == tmp_path / "OmniForm.app"
    loose = tmp_path / "OmniForm"
    loose.write_bytes(b"exe")
    assert updater.app_bundle_path(loose) is None
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    assert is_installed_build(exe, frozen=True)
    assert not is_installed_build(exe, frozen=False)
    assert not is_installed_build(loose, frozen=True)


def test_macos_helper_script_uses_only_system_tools(tmp_path, monkeypatch):
    """macOS 没有 PowerShell，助手必须只依赖 ditto / shasum / xattr / open。"""
    exe = _make_bundle(tmp_path)
    installer = tmp_path / "OmniForm-1.44.0-macos-arm64.zip"
    installer.write_bytes(b"zip")
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    monkeypatch.setattr(updater, "updates_dir", lambda *a: tmp_path / "data" / "updates")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))

    script = spawn_update_helper(installer, exe, ["--port", "8766"], 42,
                                 version="1.44.0", expected_sha256="B" * 64)
    try:
        text = script.read_text(encoding="utf-8")
        assert text.startswith("#!/bin/bash")
        assert "while kill -0 \"$PARENT_PID\" 2>/dev/null" in text
        assert "ditto -x -k \"$ZIP\"" in text
        assert "shasum -a 256" in text
        assert "EXPECTED='bbbb" in text
        assert "xattr -dr com.apple.quarantine" in text
        assert "ARGS=('--port' '8766')" in text
        assert "open -n \"$APP\"" in text
        assert "omniform-new" in text and "omniform-old" in text
        assert "write_status installed" in text
        assert "data/logs" in text.replace("\\", "/")
        # 不能混进 PowerShell 的东西
        assert "Get-FileHash" not in text
        assert calls and calls[0][0][0][0] == "/bin/bash"
        assert calls[0][1]["start_new_session"] is True
    finally:
        script.unlink(missing_ok=True)


def test_macos_helper_rejects_non_bundle_target(tmp_path, monkeypatch):
    monkeypatch.setattr(updater.sys, "platform", "darwin")
    installer = tmp_path / "OmniForm-1.44.0-macos-arm64.zip"
    installer.write_bytes(b"zip")
    loose = tmp_path / "OmniForm"
    loose.write_bytes(b"exe")
    with pytest.raises(UpdateError) as exc:
        spawn_update_helper(installer, loose, [], 1)
    assert ".app" in str(exc.value)


def test_previous_installer_accepts_macos_zip(tmp_path):
    (tmp_path / "OmniForm-1.43.4-macos-arm64.zip").write_bytes(b"zip")
    (tmp_path / "OmniForm-1.44.0-macos-arm64.zip").write_bytes(b"zip")
    (tmp_path / "OmniForm-Setup-1.43.0.exe").write_bytes(b"exe")
    assert find_previous_installer(tmp_path, "1.45.0").name == \
        "OmniForm-1.44.0-macos-arm64.zip"
    assert find_previous_installer(tmp_path, "1.44.0").name == \
        "OmniForm-1.43.4-macos-arm64.zip"


def test_version_from_installer_name_covers_all_platforms():
    assert updater.version_from_installer_name(
        Path("OmniForm-Setup-1.43.4.exe")) == "1.43.4"
    assert updater.version_from_installer_name(
        Path("OmniForm-1.43.4-macos-arm64.zip")) == "1.43.4"
    assert updater.version_from_installer_name(
        Path("OmniForm-1.43.4-linux-x86_64.AppImage")) == "1.43.4"


@pytest.mark.skipif(os.name == "nt", reason="Windows 走 Authenticode")
def test_describe_code_signature_is_not_applicable_off_windows(tmp_path):
    from infrastructure.signature import describe_code_signature

    target = tmp_path / "OmniForm-1.44.0-macos-arm64.zip"
    target.write_bytes(b"zip")
    info = describe_code_signature(target)
    assert info.status == "NotApplicable"
    assert not info.valid


def test_linux_helper_replaces_appimage_in_place(tmp_path, monkeypatch):
    """Linux 上没有「安装器」，改的是 AppImage 文件本身，脚本必须能回滚。"""
    appimage = tmp_path / "OmniForm-1.44.0-linux-x86_64.AppImage"
    appimage.write_bytes(b"\x7fELF-appimage")
    appimage.chmod(0o755)
    installer = tmp_path / "data" / "updates" / \
        "OmniForm-1.45.0-linux-x86_64.AppImage"
    installer.parent.mkdir(parents=True)
    installer.write_bytes(b"\x7fELF-new")

    monkeypatch.setattr(updater.sys, "platform", "linux")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    monkeypatch.setenv("APPDIR", "/tmp/.mount_OmniFormXXXX")
    monkeypatch.setattr(updater, "updates_dir", lambda *a: tmp_path / "data" / "updates")
    calls = []
    monkeypatch.setattr(updater.subprocess, "Popen", lambda *a, **k: calls.append((a, k)))

    script = spawn_update_helper(installer, appimage, ["--port", "8766"], 7,
                                 version="1.45.0", expected_sha256="C" * 64)
    try:
        text = script.read_text(encoding="utf-8")
        assert text.startswith("#!/bin/bash")
        # 要等父进程退出、还要等 squashfs 卸载，否则写镜像会 EBUSY
        assert "while kill -0 \"$PARENT_PID\" 2>/dev/null" in text
        assert "mountpoint -q \"$APPDIR\"" in text
        # 暂存与备份都必须在目标同目录，才能原子 rename
        assert "NEW=\"$TARGET.omniform-new\"" in text
        assert "BACKUP=\"$TARGET.omniform-old\"" in text
        assert "sha256sum \"$ZIP\"" in text
        assert "EXPECTED='cccc" in text
        assert "ARGS=('--port' '8766')" in text
        assert "nohup \"$TARGET\"" in text
        assert "write_status installed" in text
        # macOS / Windows 的东西不能混进来
        assert "ditto" not in text
        assert "Get-FileHash" not in text
        assert calls and calls[0][0][0][0] == "/bin/bash"
        assert calls[0][1]["start_new_session"] is True
    finally:
        script.unlink(missing_ok=True)


def test_linux_helper_rejects_non_appimage(tmp_path, monkeypatch):
    """deb / 源码运行时没有可替换的镜像，必须明确拒绝而不是猜路径。"""
    monkeypatch.setattr(updater.sys, "platform", "linux")
    monkeypatch.delenv("APPIMAGE", raising=False)
    installer = tmp_path / "OmniForm-1.45.0-linux-x86_64.AppImage"
    installer.write_bytes(b"\x7fELF")
    loose = tmp_path / "OmniForm"
    loose.write_bytes(b"\x7fELF")
    with pytest.raises(UpdateError) as exc:
        spawn_update_helper(installer, loose, [], 1)
    assert "AppImage" in str(exc.value)


def test_appimage_path_prefers_runtime_env(tmp_path, monkeypatch):
    appimage = tmp_path / "OmniForm-1.44.0-linux-x86_64.AppImage"
    appimage.write_bytes(b"\x7fELF")
    mounted = tmp_path / ".mount_OmniFormABC" / "usr" / "bin" / "OmniForm"
    mounted.parent.mkdir(parents=True)
    mounted.write_bytes(b"\x7fELF")

    monkeypatch.setenv("APPIMAGE", str(appimage))
    assert updater.appimage_path(mounted) == appimage.resolve()


def test_is_installed_build_accepts_linux_appimage(tmp_path, monkeypatch):
    appimage = tmp_path / "OmniForm-1.44.0-linux-x86_64.AppImage"
    appimage.write_bytes(b"\x7fELF")
    loose = tmp_path / "OmniForm"
    loose.write_bytes(b"\x7fELF")

    monkeypatch.setattr(updater.sys, "platform", "linux")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    assert is_installed_build(appimage, frozen=True)
    monkeypatch.delenv("APPIMAGE", raising=False)
    assert not is_installed_build(loose, frozen=True)
    assert not is_installed_build(appimage, frozen=False)


def test_previous_installer_accepts_appimage(tmp_path):
    (tmp_path / "OmniForm-1.43.0-linux-x86_64.AppImage").write_bytes(b"\x7fELF")
    (tmp_path / "OmniForm-1.44.0-linux-x86_64.AppImage").write_bytes(b"\x7fELF")
    assert find_previous_installer(tmp_path, "1.45.0").name == \
        "OmniForm-1.44.0-linux-x86_64.AppImage"
    assert find_previous_installer(tmp_path, "1.44.0").name == \
        "OmniForm-1.43.0-linux-x86_64.AppImage"
