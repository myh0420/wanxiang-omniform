"""批次 94/101：CLI update 子命令测试（本地回环，不连外网）。"""
import hashlib
from types import SimpleNamespace

import pytest

from infrastructure import updater
from interfaces import cli


def _linux_manifest(root, base_url, version="1.2.0"):
    """造一个 Windows + Linux 双平台、Linux 三包的清单。"""
    exe = root / f"OmniForm-Setup-{version}.exe"
    exe.write_bytes(b"win-bytes")
    app = root / f"OmniForm-{version}-linux-x86_64.AppImage"
    app.write_bytes(b"appimage-bytes")
    deb = root / f"OmniForm-{version}-linux-amd64.deb"
    deb.write_bytes(b"deb-bytes")
    tar = root / f"OmniForm-{version}-linux-x86_64.tar.gz"
    tar.write_bytes(b"tarball-bytes")
    manifest = updater.build_manifest(
        version, base_url,
        {"windows-x64": [exe], "linux-x64": [app, deb, tar]})
    (root / "update.json").write_text(
        json_text(manifest), encoding="utf-8")
    return app, deb, tar


def json_text(manifest):
    import json
    return json.dumps(manifest, ensure_ascii=False)


def _args(**kw):
    base = {"manifest": "", "current": "1.0.0", "platform": "linux-x64",
            "asset": "", "all": False, "to": "", "timeout": 5.0,
            "json": True}
    base.update(kw)
    return SimpleNamespace(**base)


def test_cli_update_check_lists_every_asset(update_server, capsys):
    root, base_url = update_server
    _linux_manifest(root, base_url)
    cli.cmd_update_check(_args(manifest=base_url + "update.json"))
    out = capsys.readouterr().out
    assert "linux-x86_64.AppImage" in out
    assert "linux-amd64.deb" in out
    assert "linux-x86_64.tar.gz" in out
    assert '"available": true' in out


def test_cli_update_download_uses_manifest_filename(update_server, tmp_path):
    """主下载在 Linux 是 AppImage，不能被旧的「.exe」命名逻辑带偏。"""
    root, base_url = update_server
    app, _, _ = _linux_manifest(root, base_url)
    cli.cmd_update_download(_args(manifest=base_url + "update.json",
                                  to=str(tmp_path / "dl")))
    saved = tmp_path / "dl" / app.name
    assert saved.is_file()
    assert saved.read_bytes() == b"appimage-bytes"


def test_cli_update_download_can_pick_one_asset(update_server, tmp_path):
    root, base_url = update_server
    _, deb, _ = _linux_manifest(root, base_url)
    cli.cmd_update_download(_args(manifest=base_url + "update.json",
                                  asset=deb.name, to=str(tmp_path / "dl")))
    saved = tmp_path / "dl" / deb.name
    assert saved.is_file()
    assert saved.read_bytes() == b"deb-bytes"


def test_cli_update_download_all_assets(update_server, tmp_path):
    root, base_url = update_server
    app, deb, tar = _linux_manifest(root, base_url)
    cli.cmd_update_download(_args(manifest=base_url + "update.json",
                                  all=True, to=str(tmp_path / "dl")))
    names = sorted(p.name for p in (tmp_path / "dl").iterdir())
    assert names == sorted([app.name, deb.name, tar.name])


def test_cli_update_check_reports_local_and_foreign(update_server, capsys):
    """--platform 查别的平台时，JSON 要给出本机平台与跨平台标记。"""
    import json
    root, base_url = update_server
    _linux_manifest(root, base_url)
    cli.cmd_update_check(_args(manifest=base_url + "update.json",
                               platform="linux-x64"))
    payload = json.loads(capsys.readouterr().out)
    assert payload["platform"] == "linux-x64"
    assert payload["local_platform"] == updater.platform_key()
    assert payload["foreign"] is (payload["platform"] != payload["local_platform"])


def test_cli_update_check_warns_when_platform_foreign(update_server, capsys,
                                                      monkeypatch):
    """文本模式要明说「这些包装不到本机」，避免下了装不上。"""
    root, base_url = update_server
    _linux_manifest(root, base_url)
    monkeypatch.setattr(cli, "platform_key", lambda: "windows-x64")
    cli.cmd_update_check(_args(manifest=base_url + "update.json",
                               platform="linux-x64", json=False))
    out = capsys.readouterr().out
    assert "这是 linux-x64 的安装包，本机是 windows-x64" in out


# ---------------------------------------------------------------- update install


def _install_args(**kw):
    base = {"manifest": "", "current": "1.0.0", "platform": "windows-x64",
            "file": "", "sha256": "", "app": "", "dry_run": False,
            "install": False, "json": False}
    base.update(kw)
    return SimpleNamespace(**base)


def _info(version="1.2.0"):
    return SimpleNamespace(latest_version=version)


def _package(tmp_path, payload=b"setup-bytes"):
    package = tmp_path / "OmniForm-Setup-1.2.0.exe"
    package.write_bytes(payload)
    app = tmp_path / "OmniForm.exe"
    app.write_bytes(b"app")
    return package, app, hashlib.sha256(payload).hexdigest()


def test_install_rejects_unsupported_platform(monkeypatch, tmp_path, capsys):
    """非 Win/macOS/Linux 一律拒绝（退出码 4）。

    文案已从「只支持 Windows」扩到三平台，断言跟着改：测的是「拒绝 + 说清支持
    哪些平台」，不钉具体措辞。
    """
    monkeypatch.setattr(cli.os, "name", "posix")
    monkeypatch.setattr(cli.sys, "platform", "freebsd14")
    with pytest.raises(SystemExit) as exc:
        cli._install_package(_install_args(), _info(), tmp_path / "x.exe", "0" * 64)
    assert exc.value.code == 4
    err = capsys.readouterr().err
    assert "自动安装支持" in err and "Windows" in err and "AppImage" in err


def test_install_rejects_portable_build(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: False)
    with pytest.raises(SystemExit) as exc:
        cli._install_package(_install_args(), _info(), tmp_path / "x.exe", "0" * 64)
    assert exc.value.code == 4
    assert "不是安装版" in capsys.readouterr().err


def test_install_reports_missing_package(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: True)
    with pytest.raises(SystemExit) as exc:
        cli._install_package(_install_args(), _info(),
                             tmp_path / "missing.exe", "0" * 64)
    assert exc.value.code == 5
    assert "找不到安装包" in capsys.readouterr().err


def test_install_stops_on_hash_mismatch(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: True)
    package, app, _ = _package(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli._install_package(_install_args(app=str(app)), _info(), package, "0" * 64)
    assert exc.value.code == 5
    assert "安装包校验失败" in capsys.readouterr().err


def test_install_requires_explicit_hash_without_manifest_match(
        monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: True)
    package, app, _ = _package(tmp_path)
    with pytest.raises(SystemExit) as exc:
        cli._install_package(_install_args(app=str(app)), _info(), package, "")
    assert exc.value.code == 5
    assert "--sha256" in capsys.readouterr().err


def test_install_dry_run_does_not_spawn(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: True)
    package, app, digest = _package(tmp_path)
    called = []
    monkeypatch.setattr(cli, "spawn_update_helper",
                        lambda *a, **k: called.append((a, k)))
    cli._install_package(_install_args(app=str(app), dry_run=True),
                         _info(), package, digest)
    out = capsys.readouterr().out
    assert "[dry-run]" in out and "1.2.0" in out
    assert called == []


def test_install_spawns_helper_with_sha(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(cli.os, "name", "nt")
    monkeypatch.setattr(cli, "is_installed_build", lambda: True)
    package, app, digest = _package(tmp_path)
    seen = {}

    def fake_spawn(installer, app_exe, app_args, parent_pid, **kwargs):
        seen.update({"installer": installer, "app": app_exe,
                     "args": app_args, "pid": parent_pid, **kwargs})
        return tmp_path / "helper.ps1"

    monkeypatch.setattr(cli, "spawn_update_helper", fake_spawn)
    cli._install_package(_install_args(app=str(app)), _info(), package, digest)
    out = capsys.readouterr().out
    assert "[就绪]" in out
    assert seen["installer"] == package and seen["app"] == app
    assert seen["expected_sha256"] == digest and seen["version"] == "1.2.0"
    assert seen["args"] == []


def test_download_install_refuses_json_output(update_server, tmp_path):
    root, base_url = update_server
    _linux_manifest(root, base_url)
    with pytest.raises(SystemExit) as exc:
        cli.cmd_update_download(_args(manifest=base_url + "update.json",
                                      to=str(tmp_path / "dl"),
                                      install=True, json=True))
    assert "--install 不能与 --json" in str(exc.value)


def test_download_install_refuses_all_assets(update_server, tmp_path):
    root, base_url = update_server
    _linux_manifest(root, base_url)
    with pytest.raises(SystemExit) as exc:
        cli.cmd_update_download(_args(manifest=base_url + "update.json",
                                      to=str(tmp_path / "dl"),
                                      install=True, all=True))
    assert "只能配合单个安装包" in str(exc.value)
