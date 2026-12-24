"""更新 API：检查、下载、产物下载，全部走真实 HTTP + 本地假更新源。"""
from __future__ import annotations

import http.client
import json
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

import interfaces.web_api as wa
from infrastructure.signature import SignatureInfo, SignerIdentity
from infrastructure.updater import UpdateInfo, make_manifest


def _get(conn, path):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, resp.read(), dict(resp.getheaders())


def _info(tmp_path, available=True):
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    installer.write_bytes(b"new-installer")
    return UpdateInfo(
        current_version=wa.__version__, latest_version="1.2.0", available=available,
        notes="更新说明", url="https://example.com/OmniForm-Setup-1.2.0.exe",
        sha256="a" * 64, size=installer.stat().st_size,
        published_at="2026-12-17T00:00:00Z", platform="windows-x64",
    )


def test_update_api_check_download_and_file(tmp_path, monkeypatch):
    info = _info(tmp_path)
    cfg = {"update_manifest_url": "https://example.com/update.json"}
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "UPDATE_ROOT", tmp_path)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: inf_path)
    inf_path = tmp_path / "OmniForm-Setup-1.2.0.exe"

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        code, raw, _ = _get(conn, "/api/update/check")
        assert code == 200
        data = json.loads(raw)
        assert data["available"] and data["latest"] == "1.2.0"
        assert data["current"] == wa.__version__

        conn.request("POST", "/api/update/download", body=b"")
        resp = conn.getresponse()
        assert resp.status == 200
        data = json.loads(resp.read())
        assert data["filename"] == "OmniForm-Setup-1.2.0.exe"
        assert data["size"] == len(b"new-installer")

        code, raw, headers = _get(
            conn, "/api/update/file?name=OmniForm-Setup-1.2.0.exe")
        assert code == 200 and raw == b"new-installer"
        assert "attachment" in headers["Content-Disposition"]

        code, _, _ = _get(conn, "/api/update/file?name=..%2Fsecret.exe")
        assert code == 400
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_api_with_real_manifest(tmp_path, monkeypatch):
    """不 mock updater：真实读取清单、真实下载并校验 SHA-256。"""
    served = tmp_path / "served"
    served.mkdir()
    installer = served / "OmniForm-Setup-99.0.0.exe"
    installer.write_bytes(b"real-update-payload")

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, directory=str(served), **kwargs)

        def log_message(self, *args):
            pass

    static = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=static.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{static.server_address[1]}/"
    (served / "update.json").write_text(
        json.dumps(make_manifest("99.0.0", installer, base)), encoding="utf-8")

    monkeypatch.setenv("OMNIFORM_UPDATE_MANIFEST", base + "update.json")
    monkeypatch.setattr(wa, "get_config", lambda: {})
    monkeypatch.setattr(wa, "UPDATE_ROOT", tmp_path / "updates")

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=20)
    try:
        code, raw, _ = _get(conn, "/api/update/check")
        assert code == 200 and json.loads(raw)["available"]

        conn.request("POST", "/api/update/download", body=b"")
        resp = conn.getresponse()
        assert resp.status == 200 and json.loads(resp.read())["size"] == 19

        code, raw, _ = _get(
            conn, "/api/update/file?name=OmniForm-Setup-99.0.0.exe")
        assert code == 200 and raw == b"real-update-payload"
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()
        static.shutdown()
        static.server_close()


def test_update_install_requires_confirmation_and_signature(tmp_path, monkeypatch):
    info = _info(tmp_path)
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    calls = []
    monkeypatch.setattr(wa, "get_config",
                        lambda: {"update_manifest_url": "https://example.com/update.json"})
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: installer)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "spawn_update_helper",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    monkeypatch.setattr(wa, "describe_code_signature",
                        lambda path: SignatureInfo("NotSigned", "0x800B0100"))
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        body = json.dumps({"confirm": True, "version": "1.2.0"}).encode()
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400
        assert "签名" in json.loads(resp.read())["error"]
        assert not calls

        conn.request("POST", "/api/update/install", body=b"{}",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400 and "确认" in json.loads(resp.read())["error"]

        monkeypatch.setattr(wa, "describe_code_signature",
                            lambda path: SignatureInfo("Valid"))
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 202 and json.loads(resp.read())["restarting"]
        assert calls
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_install_unsigned_allowed_only_when_opted_in(tmp_path, monkeypatch):
    info = _info(tmp_path)
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    calls = []
    cfg = {"update_manifest_url": "https://example.com/update.json",
           "allow_unsigned_updates": True}
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: installer)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "spawn_update_helper",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    monkeypatch.setattr(wa, "describe_code_signature",
                        lambda path: SignatureInfo("NotSigned", "0x800B0100"))
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        body = json.dumps({"confirm": True, "version": "1.2.0"}).encode()
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 202 and payload["unsigned"] is True
        assert calls and calls[0][1]["expected_sha256"] == "a" * 64
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_install_unsigned_rejects_bad_signature_and_publisher(tmp_path, monkeypatch):
    info = _info(tmp_path)
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    calls = []
    cfg = {"update_manifest_url": "https://example.com/update.json",
           "allow_unsigned_updates": True}
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: installer)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "spawn_update_helper",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        body = json.dumps({"confirm": True, "version": "1.2.0"}).encode()
        monkeypatch.setattr(wa, "describe_code_signature",
                            lambda path: SignatureInfo("BadDigest", "0x80096010"))
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400 and not calls

        monkeypatch.setattr(wa, "describe_code_signature",
                            lambda path: SignatureInfo("NotSigned", "0x800B0100"))
        claimed = type(info)(**{**info.__dict__, "publisher": "CN=Claimed"})
        monkeypatch.setattr(wa, "check_update", lambda *a, **k: claimed)
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400 and not calls
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_settings_unsigned_toggle_requires_confirmation(tmp_path, monkeypatch):
    from infrastructure.config import ConfigStore

    cfg = ConfigStore(tmp_path / "config.json")
    cfg.set("allow_unsigned_updates", False)
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        body = json.dumps({"allow_unsigned_updates": True}).encode()
        conn.request("POST", "/api/settings", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400 and "确认" in json.loads(resp.read())["error"]

        body = json.dumps({"allow_unsigned_updates": True,
                           "confirm_unsigned": True}).encode()
        conn.request("POST", "/api/settings", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 200 and payload["allow_unsigned_updates"] is True
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_api_reports_missing_source(tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "get_config", lambda: {})
    monkeypatch.delenv("OMNIFORM_UPDATE_MANIFEST", raising=False)

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        code, raw, _ = _get(conn, "/api/update/check")
        assert code == 400
        payload = json.loads(raw)
        assert "update_manifest_url" in payload["error"]
        assert payload["error_code"] == "update.not_configured"
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_install_rejects_publisher_mismatch(tmp_path, monkeypatch):
    info = _info(tmp_path)
    info = type(info)(**{**info.__dict__, "publisher": "CN=Expected Publisher",
                         "signer_thumbprint": "A" * 40})
    installer = tmp_path / "OmniForm-Setup-1.2.0.exe"
    monkeypatch.setattr(wa, "get_config", lambda: {
        "update_manifest_url": "https://example.com/update.json"})
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: installer)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "describe_code_signature", lambda path: SignatureInfo("Valid"))
    monkeypatch.setattr(wa, "inspect_signer", lambda path: SignerIdentity(
        subject="CN=Other Publisher", thumbprint="A" * 40))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        body = json.dumps({"confirm": True, "version": "1.2.0"}).encode()
        conn.request("POST", "/api/update/install", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400
        assert "证书身份" in json.loads(resp.read())["error"]
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_rollback_uses_previous_installer(tmp_path, monkeypatch):
    updates = tmp_path / "updates"
    updates.mkdir()
    old = updates / "OmniForm-Setup-1.0.0.exe"
    old.write_bytes(b"old-installer")
    calls = []
    monkeypatch.setattr(wa, "UPDATE_ROOT", updates)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "describe_code_signature", lambda path: SignatureInfo("Valid"))
    monkeypatch.setattr(wa, "spawn_update_helper",
                        lambda *a, **k: calls.append((a, k)))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    wa._installing = False

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        conn.request("POST", "/api/update/rollback", body=b"{}",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400 and "确认" in json.loads(resp.read())["error"]

        body = json.dumps({"confirm": True}).encode()
        conn.request("POST", "/api/update/rollback", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 202
        assert calls and calls[0][1]["version"] == "1.0.0"
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_api_reports_assets_and_downloads_named(tmp_path, monkeypatch):
    """同平台多包：check 要列出全部，download 带 asset 时下指定包。"""
    from infrastructure.updater import UpdateAsset

    deb = UpdateAsset("OmniForm-1.2.0-linux-amd64.deb",
                      "https://example.com/a.deb", "b" * 64, 11)
    tar = UpdateAsset("OmniForm-1.2.0-linux-x86_64.tar.gz",
                      "https://example.com/b.tar.gz", "c" * 64, 12)
    info = UpdateInfo(
        current_version=wa.__version__, latest_version="1.2.0",
        available=True, notes="更新说明", url=deb.url, sha256=deb.sha256,
        size=deb.size, published_at="2026-12-23T00:00:00Z",
        platform="linux-x64", assets=(deb, tar),
    )
    cfg = {"update_manifest_url": "https://example.com/update.json"}
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "UPDATE_ROOT", tmp_path)

    saved = tmp_path / deb.name
    saved.write_bytes(b"deb-payload")
    calls = []

    def _fake_asset(asset, dest, timeout=60.0, progress=None):
        calls.append(asset.name)
        return saved

    monkeypatch.setattr(wa, "download_asset", _fake_asset)
    wa._verified_update_names.clear()

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1],
                                      timeout=10)
    try:
        code, raw, _ = _get(conn, "/api/update/check")
        assert code == 200
        data = json.loads(raw)
        assert data["main_asset"] == deb.name
        assert data["local_platform"]
        assert data["foreign"] is (info.platform != data["local_platform"])
        assert [a["name"] for a in data["assets"]] == [deb.name, tar.name]
        assert data["assets"][1]["size"] == tar.size

        body = json.dumps({"asset": deb.name}).encode("utf-8")
        conn.request("POST", "/api/update/download", body=body)
        resp = conn.getresponse()
        assert resp.status == 200
        payload = json.loads(resp.read())
        assert payload["filename"] == deb.name
        assert payload["size"] == len(b"deb-payload")
        assert calls == [deb.name]

        body = json.dumps({"asset": "nope.deb"}).encode("utf-8")
        conn.request("POST", "/api/update/download", body=body)
        resp = conn.getresponse()
        assert resp.status == 400
        assert "nope.deb" in json.loads(resp.read())["error"]

        # 校验过的包才发得出去：deb 放过，同平台但没下过的 tar.gz 仍拒绝。
        code, raw, _ = _get(
            conn, "/api/update/file?name=" + deb.name)
        assert code == 200 and raw == b"deb-payload"
        code, _, _ = _get(conn, "/api/update/file?name=" + tar.name)
        assert code == 400
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_update_receipt_settings_and_ack(tmp_path, monkeypatch):
    """上次升级的回执只出现一次：settings 带出，POST ack 后清空。"""
    from infrastructure import updater as up

    monkeypatch.setattr(
        up, "updates_dir", lambda app_dir=None: tmp_path / "data" / "updates")
    stamp = "2026-12-23T10:05:00+08:00"
    status = tmp_path / "data" / "updates" / "status.json"
    status.parent.mkdir(parents=True)
    status.write_text(json.dumps({
        "state": "installed", "version": "1.43.0", "message": "安装完成",
        "installer": str(tmp_path / "OmniForm-Setup-1.43.0.exe"),
        "exit_code": 0, "updated_at": stamp,
    }), encoding="utf-8")

    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=10)
    try:
        code, raw, _ = _get(conn, "/api/settings")
        assert code == 200
        receipt = json.loads(raw)["update_receipt"]
        assert receipt["state"] == "installed"
        assert receipt["version"] == "1.43.0"
        assert receipt["log"].endswith("update.log")

        conn.request("POST", "/api/update/ack", body=b"{}",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 400
        assert json.loads(resp.read())["error_code"] == "http.update_ack_missing"

        body = json.dumps({"updated_at": "2020-01-01T00:00:00+08:00"}).encode()
        conn.request("POST", "/api/update/ack", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        assert resp.status == 409
        assert json.loads(resp.read())["error_code"] == "http.update_ack_stale"

        body = json.dumps({"updated_at": stamp}).encode()
        conn.request("POST", "/api/update/ack", body=body,
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 200 and payload["ok"]
        assert payload["updated_at"] == stamp

        code, raw, _ = _get(conn, "/api/settings")
        assert json.loads(raw)["update_receipt"] == {}
        assert (tmp_path / "data" / "updates" / "ack.json").is_file()
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()
