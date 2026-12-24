"""输出路径可见与「打开所在目录」：产物落到哪、能不能就地定位。

覆盖三件事：
1. reveal 的命令拼装按平台分流，无图形环境给可读错误；
2. 接口只认「任务自己的产物」或「输出目录下的路径」，别处一律 403；
3. 设置页拿到当前/默认输出目录，并能判断是否自定义、是否存在。
"""
from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path

import pytest

import interfaces.web_api as wa
from infrastructure import reveal


def _post_json(conn, path: str, payload: dict):
    body = json.dumps(payload).encode()
    conn.request("POST", path, body=body,
                 headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


def _get_json(conn, path: str):
    conn.request("GET", path)
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


# ---------- reveal 命令 ----------

def test_reveal_command_per_platform(tmp_path):
    folder = tmp_path / "out"
    folder.mkdir()
    photo = folder / "a b.jpg"
    photo.write_bytes(b"x")

    win_dir = reveal.reveal_command(folder, "windows")
    assert win_dir[0] == "explorer" and win_dir[1] == str(folder)
    win_file = reveal.reveal_command(photo, "windows")
    assert win_file[0] == "explorer" and win_file[1] == f"/select,{photo}"

    mac_file = reveal.reveal_command(photo, "macos")
    assert mac_file[:2] == ["open", "-R"] and mac_file[2] == str(photo)
    mac_dir = reveal.reveal_command(folder, "macos")
    assert mac_dir == ["open", str(folder)]

    # Linux 没有「选中文件」的等价能力，退化成打开父目录
    linux_file = reveal.reveal_command(photo, "linux")
    assert linux_file == ["xdg-open", str(folder)]
    linux_dir = reveal.reveal_command(folder, "linux")
    assert linux_dir == ["xdg-open", str(folder)]


def test_reveal_rejects_missing_path_and_headless_linux(tmp_path):
    with pytest.raises(reveal.RevealError):
        reveal.open_in_file_manager(tmp_path / "nope", "windows",
                                    runner=lambda cmd: None)
    with pytest.raises(reveal.RevealError) as exc:
        reveal.open_in_file_manager(tmp_path, "linux", runner=lambda cmd: None)
    assert "图形桌面" in str(exc.value) or "DISPLAY" in str(exc.value)


def test_reveal_reports_missing_command(tmp_path):
    def boom(cmd):
        raise FileNotFoundError(cmd[0])

    with pytest.raises(reveal.RevealError) as exc:
        reveal.open_in_file_manager(tmp_path, "windows", runner=boom)
    assert "explorer" in str(exc.value)


def test_reveal_calls_runner_with_platform_command(tmp_path):
    target = tmp_path / "result.zip"
    target.write_bytes(b"zip")
    calls = []
    opened = reveal.open_in_file_manager(target, "windows",
                                         runner=lambda cmd: calls.append(cmd))
    assert calls and calls[0][0] == "explorer" and calls[0][1].startswith("/select,")
    assert opened == tmp_path


# ---------- 接口 ----------

@pytest.fixture()
def server_env(tmp_path, monkeypatch):
    out = tmp_path / "custom-out"
    default = tmp_path / "default-out"
    out.mkdir()
    default.mkdir()
    monkeypatch.setattr(wa, "output_root", lambda: out)
    monkeypatch.setattr(wa, "DEFAULT_OUTPUT_DIR", default)
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=15)
    try:
        yield conn, out, default
    finally:
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_reveal_opens_product_inside_output_root(server_env, monkeypatch):
    conn, out, _ = server_env
    product = out / "unzipped"
    product.mkdir()
    (product / "readme.txt").write_text("ok", encoding="utf-8")
    opened = []
    monkeypatch.setattr(wa, "open_in_file_manager", lambda target: opened.append(target) or target)

    code, data = _post_json(conn, "/api/reveal", {"path": str(product)})
    assert code == 200 and data["ok"] is True
    assert opened and Path(opened[0]) == product


def test_reveal_rejects_path_outside_output_roots(server_env, monkeypatch):
    conn, _, _ = server_env
    outside = Path(__file__).resolve()          # 源码目录，绝不该被当作产物
    opened = []
    monkeypatch.setattr(wa, "open_in_file_manager", lambda target: opened.append(target) or target)

    code, data = _post_json(conn, "/api/reveal", {"path": str(outside)})
    assert code == 403 and data["error_code"] == "http.reveal_forbidden"
    assert not opened


def test_reveal_requires_target(server_env):
    conn, _, _ = server_env
    code, data = _post_json(conn, "/api/reveal", {})
    assert code == 400 and data["error_code"] == "http.reveal_target_missing"

    code, data = _post_json(conn, "/api/reveal", {"job_id": "no-such-job"})
    assert code == 404 and data["error_code"] == "http.unknown_job"


def test_reveal_reports_missing_product(server_env):
    conn, out, _ = server_env
    code, data = _post_json(conn, "/api/reveal", {"path": str(out / "gone.bin")})
    assert code == 404 and data["error_code"] == "http.reveal_missing"


def test_reveal_falls_back_to_path_when_job_is_gone(server_env, monkeypatch):
    """历史记录里的 job_id 只在当次进程有效；重启后仍要能用持久路径打开。"""
    conn, out, _ = server_env
    product = out / "数学试卷-1"
    product.mkdir()
    opened = []
    monkeypatch.setattr(wa, "open_in_file_manager", lambda target: opened.append(target) or target)

    code, data = _post_json(conn, "/api/reveal",
                            {"job_id": "stale-job-from-last-run", "path": str(product)})
    assert code == 200 and data["ok"] is True
    assert opened and Path(opened[0]) == product

    # 退到 path 之后仍然要过输出根校验，不能因为带了个假 job_id 就绕过
    outside = Path(__file__).resolve()
    code, data = _post_json(conn, "/api/reveal",
                            {"job_id": "stale-job-from-last-run", "path": str(outside)})
    assert code == 403 and data["error_code"] == "http.reveal_forbidden"


def test_settings_exposes_output_dir_state(server_env):
    conn, out, default = server_env
    code, data = _get_json(conn, "/api/settings")
    assert code == 200
    assert Path(data["output_dir"]) == out
    assert Path(data["default_output_dir"]) == default
    assert data["output_dir_exists"] is True
    assert data["output_dir_custom"] is True


def test_output_path_of_returns_absolute_product_path(tmp_path):
    """任务视图与历史行都靠它给绝对路径：前端才有东西可显示、可定位。"""
    product = tmp_path / "x.webp"
    product.write_bytes(b"webp")

    class Job:
        output = product

    assert Path(wa.output_path_of(Job())) == product.resolve()

    class NoOutput:
        output = None

    assert wa.output_path_of(NoOutput()) == ""


def test_output_roots_include_current_and_default(tmp_path, monkeypatch):
    out = tmp_path / "custom"
    default = tmp_path / "default"
    monkeypatch.setattr(wa, "output_root", lambda: out)
    monkeypatch.setattr(wa, "DEFAULT_OUTPUT_DIR", default)
    roots = wa.output_roots()
    assert out.resolve() in roots and default.resolve() in roots
    assert wa._under_roots(out / "a" / "b.txt", roots) is True
    assert wa._under_roots(default / "c.zip", roots) is True
    assert wa._under_roots(tmp_path / "sibling" / "d.txt", roots) is False


# ---------- 未签名放行策略 ----------

def _install_env(tmp_path, monkeypatch, *, signed, allowed):
    from infrastructure.signature import SignatureInfo
    from infrastructure.updater import UpdateInfo

    installer = tmp_path / "OmniForm-Setup-1.9.0.exe"
    installer.write_bytes(b"installer")
    info = UpdateInfo(
        current_version=wa.__version__, latest_version="1.9.0", available=True,
        notes="", url="https://example.com/OmniForm-Setup-1.9.0.exe",
        sha256="a" * 64, size=installer.stat().st_size,
        published_at="", platform="windows-x64", signed=signed,
    )
    cfg = {"update_manifest_url": "https://example.com/update.json",
           "allow_unsigned_updates": allowed}
    calls: list = []
    monkeypatch.setattr(wa, "get_config", lambda: cfg)
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: info)
    monkeypatch.setattr(wa, "download_update", lambda inf, dest: installer)
    monkeypatch.setattr(wa, "is_installed_build", lambda: True)
    monkeypatch.setattr(wa, "spawn_update_helper",
                        lambda *a, **k: calls.append(k))
    monkeypatch.setattr(wa, "_exit_process", lambda: None)
    monkeypatch.setattr(wa, "describe_code_signature",
                        lambda path: SignatureInfo("NotSigned", "0x800B0100"))
    wa._installing = False
    return calls


def _post_install(conn):
    body = json.dumps({"confirm": True, "version": "1.9.0"}).encode()
    conn.request("POST", "/api/update/install", body=body,
                 headers={"Content-Type": "application/json"})
    resp = conn.getresponse()
    return resp.status, json.loads(resp.read())


@pytest.fixture()
def update_conn():
    srv = wa.create_server("127.0.0.1", 0)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    conn = http.client.HTTPConnection("127.0.0.1", srv.server_address[1], timeout=15)
    try:
        yield conn
    finally:
        wa._installing = False
        conn.close()
        srv.shutdown()
        srv.server_close()


def test_unsigned_installer_accepted_when_manifest_verified(tmp_path, monkeypatch, update_conn):
    """清单验签通过 + SHA-256 由 download_update 保证 → 未签名也放行，不必开开关。"""
    calls = _install_env(tmp_path, monkeypatch, signed=True, allowed=False)
    code, data = _post_install(update_conn)
    assert code == 202 and data["unsigned"] is True
    assert data["verified_by"] == "manifest+sha256"
    assert calls and calls[0]["expected_sha256"] == "a" * 64


def test_unsigned_installer_rejected_when_manifest_unsigned_and_switch_off(
        tmp_path, monkeypatch, update_conn):
    calls = _install_env(tmp_path, monkeypatch, signed=False, allowed=False)
    code, data = _post_install(update_conn)
    assert code == 400 and data["error_code"] == "http.signature_verify_failed"
    assert not calls


def test_unsigned_installer_falls_back_to_switch_for_unsigned_manifest(
        tmp_path, monkeypatch, update_conn):
    calls = _install_env(tmp_path, monkeypatch, signed=False, allowed=True)
    code, data = _post_install(update_conn)
    assert code == 202 and data["verified_by"] == "unsigned-opt-in"
    assert calls


def test_verified_manifest_still_rejects_claimed_publisher(tmp_path, monkeypatch, update_conn):
    """清单说「这是某某发布的」，包却没有签名：声明与事实不符，一律拒绝。"""
    _install_env(tmp_path, monkeypatch, signed=True, allowed=True)
    from infrastructure.updater import UpdateInfo
    claimed = UpdateInfo(
        current_version=wa.__version__, latest_version="1.9.0", available=True,
        notes="", url="https://example.com/OmniForm-Setup-1.9.0.exe",
        sha256="a" * 64, size=10, published_at="", platform="windows-x64",
        signed=True, publisher="CN=Claimed",
    )
    monkeypatch.setattr(wa, "check_update", lambda *a, **k: claimed)
    code, data = _post_install(update_conn)
    assert code == 400 and data["error_code"] == "http.publisher_unsigned"
