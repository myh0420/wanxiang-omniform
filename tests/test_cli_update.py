"""批次 94：CLI update 子命令测试（本地回环，不连外网）。"""
from types import SimpleNamespace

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
