"""1.43.6：升级目录统一、installing 自愈、旧安装包清理。

真机演练暴露的三个问题都在这里锁死：
1. 助手状态写在 exe 目录、下载包写在可写根，两处分裂导致回执与回滚读不到；
2. 助手被安装器的重启管理器关掉后状态永久停在 installing；
3. 每版安装包约 150–200 MB，从不清理。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from infrastructure import updater

OLD_STAMP = "2026-12-24T10:58:21.8067120Z"


@pytest.fixture
def frozen(tmp_path, monkeypatch):
    """把可写根指到临时目录，并伪装成打包版。"""
    monkeypatch.setattr(updater, "BASE_ROOT", tmp_path)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    return tmp_path


def _write_status(path: Path, **fields) -> None:
    payload = {
        "state": "installing",
        "version": updater.APP_VERSION,
        "message": "安装器已启动，等待旧进程退出",
        "installer": str(path.parent / "OmniForm-Setup-x.exe"),
        "exit_code": 0,
        "updated_at": OLD_STAMP,
    }
    payload.update(fields)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")


def test_updates_dir_follows_base_root(frozen):
    assert updater.updates_dir() == frozen / "data" / "updates"
    assert updater.status_path() == frozen / "data" / "updates" / "status.json"


def test_legacy_dir_is_exe_dir(frozen, monkeypatch):
    exe_dir = frozen / "OmniForm"
    monkeypatch.setattr(updater.sys, "executable", str(exe_dir / "OmniForm.exe"))
    assert updater.legacy_updates_dirs() == [exe_dir / "data" / "updates"]


def test_status_in_legacy_dir_is_still_read(frozen, monkeypatch):
    exe_dir = frozen / "OmniForm"
    monkeypatch.setattr(updater.sys, "executable", str(exe_dir / "OmniForm.exe"))
    legacy = exe_dir / "data" / "updates" / "status.json"
    _write_status(legacy, state="failed", version="1.43.5", message="安装器退出码 1")
    monkeypatch.setattr(updater, "_PROCESS_STARTED_UTC", OLD_STAMP[:19])
    status = updater.read_update_status()
    assert status["state"] == "failed"
    assert status["message"] == "安装器退出码 1"


def test_installing_is_healed_when_new_version_is_running(frozen, monkeypatch):
    status_file = frozen / "data" / "updates" / "status.json"
    _write_status(status_file)
    monkeypatch.setattr(updater, "_PROCESS_STARTED_UTC", "2099-01-01T00:00:00")

    status = updater.read_update_status()

    assert status["state"] == "installed"
    assert "补记" in status["message"]
    saved = json.loads(status_file.read_text(encoding="utf-8"))
    assert saved["state"] == "installed"
    log = frozen / "data" / "logs" / "update.log"
    assert "状态自愈" in log.read_text(encoding="utf-8")


def test_installing_written_by_this_process_is_kept(frozen):
    status_file = frozen / "data" / "updates" / "status.json"
    _write_status(status_file, updated_at="2099-01-01T00:00:01Z")
    status = updater.read_update_status()
    assert status["state"] == "installing"


def test_installing_for_other_version_is_kept(frozen, monkeypatch):
    status_file = frozen / "data" / "updates" / "status.json"
    _write_status(status_file, version="1.43.7")
    monkeypatch.setattr(updater, "_PROCESS_STARTED_UTC", "2099-01-01T00:00:00")
    assert updater.read_update_status()["state"] == "installing"


def test_installing_is_kept_when_not_frozen(tmp_path, monkeypatch):
    monkeypatch.setattr(updater, "BASE_ROOT", tmp_path)
    monkeypatch.setattr(sys, "frozen", False, raising=False)
    status_file = tmp_path / "data" / "updates" / "status.json"
    _write_status(status_file)
    monkeypatch.setattr(updater, "_PROCESS_STARTED_UTC", "2099-01-01T00:00:00")
    assert updater.read_update_status()["state"] == "installing"


def test_receipt_appears_after_heal(frozen, monkeypatch):
    status_file = frozen / "data" / "updates" / "status.json"
    _write_status(status_file)
    monkeypatch.setattr(updater, "_PROCESS_STARTED_UTC", "2099-01-01T00:00:00")

    receipt = updater.read_update_receipt()

    assert receipt["state"] == "installed"
    assert receipt["version"] == updater.APP_VERSION
    assert receipt["log"].endswith("update.log")


def test_prune_keeps_latest_and_previous(tmp_path):
    names = ["OmniForm-Setup-1.43.0.exe", "OmniForm-Setup-1.43.4.exe",
             "OmniForm-Setup-1.43.5.exe", "OmniForm-Setup-1.43.6.exe"]
    for name in names:
        (tmp_path / name).write_bytes(b"x")

    removed = updater.prune_update_installers("1.43.6", dest_dir=tmp_path)

    assert sorted(removed) == ["OmniForm-Setup-1.43.0.exe",
                               "OmniForm-Setup-1.43.4.exe"]
    left = sorted(p.name for p in tmp_path.glob("OmniForm-*"))
    assert left == ["OmniForm-Setup-1.43.5.exe", "OmniForm-Setup-1.43.6.exe"]
    previous = updater.find_previous_installer(tmp_path, "1.43.6")
    assert previous is not None and previous.name == "OmniForm-Setup-1.43.5.exe"


def test_prune_ignores_partial_downloads(tmp_path):
    (tmp_path / "OmniForm-Setup-1.43.6.exe").write_bytes(b"x")
    (tmp_path / "OmniForm-Setup-1.43.6.exe.part").write_bytes(b"x")
    assert updater.prune_update_installers("1.43.6", dest_dir=tmp_path) == []
    assert (tmp_path / "OmniForm-Setup-1.43.6.exe.part").is_file()
