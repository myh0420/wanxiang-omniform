"""快速冒烟：不依赖外部二进制，只验证组装、注册表与插件声明能起来。

慢的真实引擎测试在 test_suites.py 里，标记为 suite。
"""
from __future__ import annotations

from bootstrap import build_service
from domain.model import DATA, IMAGE, Format
from infrastructure.engines.manager import EngineManager, EngineSpec, find_soffice, sha256_file
from application.watcher import FolderWatcher


def test_data_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("csv", DATA))}
    assert {"xlsx", "json", "jsonl", "tsv"} <= exts


def test_image_domain_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("png", IMAGE))}
    # jpeg 是 jpg 的别名：不重复出现在目标列表，但转换时允许产出 .jpeg
    assert {"jpg", "webp", "gif", "bmp", "tiff"} <= exts


def test_archive_folder_targets():
    svc = build_service()
    exts = {t.ext for t in svc.registry.targets_for(Format("dir", "folder"))}
    assert {"zip", "7z", "tar", "tar.gz", "tar.xz"} <= exts


def test_engine_manager_missing_and_metadata(tmp_path):
    spec = EngineSpec("libreoffice", "LibreOffice", "test", "https://example.invalid/x.msi",
                      "0" * 64, "x.msi", 1)
    status = EngineManager(tmp_path, spec).status()
    assert status["id"] == "libreoffice"
    assert status["ready"] is False
    assert status["state"] == "idle"
    assert status["download_mb"] == 1


def test_engine_manager_finds_bundled_soffice(tmp_path):
    exe = tmp_path / "tools" / "libreoffice" / "program" / "soffice.exe"
    exe.parent.mkdir(parents=True)
    exe.write_bytes(b"stub")
    spec = EngineSpec("libreoffice", "LibreOffice", "test", "https://example.invalid/x.msi",
                      "0" * 64, "x.msi", 1)
    assert find_soffice(tmp_path) == exe
    status = EngineManager(tmp_path, spec).status()
    assert status["ready"] is True
    assert status["source"] == "bundled"
    assert status["progress"] == 100


def test_engine_manager_sha256(tmp_path):
    p = tmp_path / "x.bin"
    p.write_bytes(b"omniform")
    assert sha256_file(p) == "3e67c59b2a37fe0248a772deea321c4fa1b9277420665fbaa92bc8409a87ec8b"


def test_folder_watcher_skips_existing_and_settles(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    old = root / "old.png"
    old.write_bytes(b"old")
    watcher = FolderWatcher(root, settle=0, state_path=tmp_path / "state.json")
    assert watcher.poll() == []

    new = root / "new.png"
    new.write_bytes(b"new")
    assert watcher.poll() == []          # 第一轮只登记，等下一轮确认稳定
    assert watcher.poll() == [new]
    watcher.mark_processed(new)
    assert watcher.poll() == []          # 已处理，不重复
    assert (tmp_path / "state.json").is_file()


def test_folder_watcher_state_survives_restart(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    state = tmp_path / "state.json"
    first = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    assert first.poll() == []
    assert first.poll() == []            # 目录为空
    old = root / "a.png"
    old.write_bytes(b"a")
    assert first.poll() == []
    assert first.poll() == [old]
    first.mark_processed(old)

    second = FolderWatcher(root, settle=0, state_path=state)
    assert second.poll() == []           # 状态文件记住了 a.png
    new = root / "b.png"
    new.write_bytes(b"b")
    assert second.poll() == []
    assert second.poll() == [new]
    second.mark_processed(new)


def test_folder_watcher_include_existing_ignores_state(tmp_path):
    root = tmp_path / "in"
    root.mkdir()
    old = root / "old.png"
    old.write_bytes(b"old")
    state = tmp_path / "state.json"
    first = FolderWatcher(root, settle=0, state_path=state)
    assert first.poll() == []
    first.mark_processed(old)

    again = FolderWatcher(root, settle=0, include_existing=True, state_path=state)
    assert again.poll() == []
    assert again.poll() == [old]


def test_folder_watcher_non_recursive(tmp_path):
    root = tmp_path / "in"
    sub = root / "sub"
    sub.mkdir(parents=True)
    deep = sub / "deep.png"
    deep.write_bytes(b"x")
    watcher = FolderWatcher(
        root, recursive=False, settle=0, include_existing=True,
        state_path=tmp_path / "state.json",
    )
    assert watcher.poll() == []
    assert watcher.poll() == []
