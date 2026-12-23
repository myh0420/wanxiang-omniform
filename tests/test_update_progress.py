"""下载进度接口与 planned_download（批次 103）。

覆盖：清单预测与真实下载的文件名/大小一致、进度读 .part、完成后登记被清理。
"""
from __future__ import annotations

import http.client
import json
import threading

import interfaces.web_api as wa
from infrastructure.updater import check_update, make_manifest, planned_download


def _manifest(root, base_url, version="9.9.9", size=1500):
    installer = root / f"OmniForm-Setup-{version}.exe"
    installer.write_bytes(b"x" * size)
    manifest = make_manifest(version, installer, base_url, notes="进度测试")
    (root / "update.json").write_text(json.dumps(manifest), encoding="utf-8")
    return installer, manifest


def _server():
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, http.client.HTTPConnection(
        "127.0.0.1", srv.server_address[1], timeout=10)


def _get(conn, path):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def test_planned_download_matches_manifest(update_server):
    root, base_url = update_server
    installer, _ = _manifest(root, base_url, size=1234)
    info = check_update(base_url + "update.json", "1.0.0")

    name, total = planned_download(info)
    assert name == installer.name and total == 1234

    named, named_total = planned_download(info, installer.name)
    assert (named, named_total) == (name, total)


def test_download_progress_reads_part_and_final(tmp_path, monkeypatch):
    monkeypatch.setattr(wa, "UPDATE_ROOT", tmp_path)
    monkeypatch.setattr(wa, "_download_targets",
                        {"OmniForm-Setup-9.9.9.exe": 1000})
    srv, conn = _server()
    try:
        (tmp_path / "OmniForm-Setup-9.9.9.exe.part").write_bytes(b"p" * 400)
        code, data = _get(conn, "/api/update/download/progress")
        assert code == 200
        assert data["name"] == "OmniForm-Setup-9.9.9.exe"
        assert data["received"] == 400 and data["total"] == 1000
        assert data["percent"] == 40 and data["downloading"] is True

        # 下完：最终文件到位，进度满格且不再显示「下载中」。
        (tmp_path / "OmniForm-Setup-9.9.9.exe.part").unlink()
        (tmp_path / "OmniForm-Setup-9.9.9.exe").write_bytes(b"f" * 1000)
        code, data = _get(conn, "/api/update/download/progress")
        assert data["received"] == 1000 and data["percent"] == 100
        assert data["downloading"] is False

        # 没有登记（没有下载在跑）时返回 available=false 的轻量响应。
        monkeypatch.setattr(wa, "_download_targets", {})
        code, data = _get(conn, "/api/update/download/progress")
        assert data == {"downloading": False}
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_download_clears_target_after_success(update_server, tmp_path, monkeypatch):
    root, base_url = update_server
    _manifest(root, base_url)
    monkeypatch.setattr(wa, "get_config", lambda: {
        "update_manifest_url": base_url + "update.json"})
    monkeypatch.setattr(wa, "UPDATE_ROOT", tmp_path)
    monkeypatch.setattr(wa, "_download_targets", {})
    srv, conn = _server()
    try:
        conn.request("POST", "/api/update/download", body=b"",
                     headers={"Content-Type": "application/json"})
        resp = conn.getresponse()
        payload = json.loads(resp.read())
        assert resp.status == 200, payload
        assert payload["filename"] == "OmniForm-Setup-9.9.9.exe"
        # 下载结束必须清掉登记，否则进度条会永远停在最后一格。
        assert wa._download_targets == {}
        code, data = _get(conn, "/api/update/download/progress")
        assert data == {"downloading": False}
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()
