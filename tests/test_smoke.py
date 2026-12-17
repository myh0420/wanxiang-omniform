"""快速冒烟：不依赖外部二进制，只验证组装、注册表与插件声明能起来。

慢的真实引擎测试在 test_suites.py 里，标记为 suite。
"""
from __future__ import annotations

from bootstrap import build_service
from domain.model import DATA, IMAGE, Format
from infrastructure.engines.manager import EngineManager, EngineSpec, find_soffice, sha256_file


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
