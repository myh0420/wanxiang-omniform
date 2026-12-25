"""LibreOffice 跨平台自动安装：平台判定、deb 打包解包、装完自检。"""

from __future__ import annotations

import io
import sys
import tarfile
from pathlib import Path

import pytest

from infrastructure.engines import manager as mgr


def _make_bundle(tmp_path: Path) -> Path:
    """造一个和官方同形的 deb 打包 tar.gz：DEBS/*.deb + readmes/。"""
    bundle = tmp_path / "LO_deb.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        for name, payload in (
            ("LibreOffice_26.8.3.1_Linux_x86-64_deb/DEBS/libobasis26.8-core_1_amd64.deb",
             b"fake-deb-core"),
            ("LibreOffice_26.8.3.1_Linux_x86-64_deb/DEBS/libreoffice26.8-core_1_amd64.deb",
             b"fake-deb-l10n"),
            ("LibreOffice_26.8.3.1_Linux_x86-64_deb/readmes/README_en-US", b"hello"),
        ):
            data = payload
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return bundle


def test_default_spec_follows_platform(monkeypatch):
    monkeypatch.setattr(sys, "platform", "linux")
    assert mgr.default_engine_spec() is mgr.LIBREOFFICE_LINUX
    monkeypatch.setattr(sys, "platform", "win32")
    assert mgr.default_engine_spec() is mgr.LIBREOFFICE


def test_linux_installable_requires_dpkg_deb(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(mgr.platform, "machine", lambda: "x86_64")
    manager = mgr.EngineManager(tmp_path, spec=mgr.LIBREOFFICE_LINUX)

    monkeypatch.setattr(mgr.shutil, "which", lambda name: None)
    assert manager._installable() is False
    assert "dpkg-deb" in manager._missing_hint()

    monkeypatch.setattr(mgr.shutil, "which", lambda name: "/usr/bin/dpkg-deb")
    assert manager._installable() is True
    assert "免 root" in manager._missing_hint()


def test_linux_arm_is_not_installable(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.setattr(mgr.platform, "machine", lambda: "aarch64")
    monkeypatch.setattr(mgr.shutil, "which", lambda name: "/usr/bin/dpkg-deb")
    manager = mgr.EngineManager(tmp_path, spec=mgr.LIBREOFFICE_LINUX)
    assert manager._installable() is False
    assert "x86-64" in manager._missing_hint()


def test_macos_hint_points_at_brew(monkeypatch, tmp_path):
    monkeypatch.setattr(sys, "platform", "darwin")
    manager = mgr.EngineManager(tmp_path, spec=mgr.LIBREOFFICE)
    assert manager._installable() is False
    assert "brew install --cask libreoffice" in manager._missing_hint()


def test_extract_deb_bundle_unpacks_all_debs(tmp_path):
    bundle = _make_bundle(tmp_path)
    seen: list[str] = []

    def fake_runner(args):
        # args = [dpkg-deb, -x, <deb>, <root>]
        seen.append(Path(args[2]).name)
        root = Path(args[3])
        (root / "opt" / "libreoffice26.8" / "program").mkdir(parents=True, exist_ok=True)
        (root / "opt" / "libreoffice26.8" / "program" / "soffice").write_text("#!/bin/sh\n")

    target = tmp_path / "staging"
    lo_root = mgr.extract_deb_bundle(bundle, target, runner=fake_runner)

    assert lo_root == target / "root" / "opt" / "libreoffice26.8"
    assert sorted(seen) == ["libobasis26.8-core_1_amd64.deb",
                            "libreoffice26.8-core_1_amd64.deb"]
    # 只解 .deb，readmes 不落地
    assert not (target / "debs" / "README_en-US").exists()


def test_extract_deb_bundle_rejects_bundle_without_deb(tmp_path):
    bundle = tmp_path / "empty.tar.gz"
    with tarfile.open(bundle, "w:gz") as tar:
        data = b"nothing here"
        info = tarfile.TarInfo("LO/readmes/README")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    with pytest.raises(RuntimeError, match="没有找到 .deb"):
        mgr.extract_deb_bundle(bundle, tmp_path / "staging",
                               runner=lambda args: None)


def test_extract_deb_bundle_reports_missing_soffice(tmp_path):
    bundle = _make_bundle(tmp_path)
    with pytest.raises(RuntimeError, match="program/soffice"):
        mgr.extract_deb_bundle(bundle, tmp_path / "staging",
                               runner=lambda args: None)


def test_verify_soffice_flags_broken_binary(monkeypatch, tmp_path):
    exe = tmp_path / "soffice"
    exe.write_text("#!/bin/sh\n")

    class FakeProc:
        returncode = 1
        stdout = ""
        stderr = "error while loading shared libraries: libuno_sal.so.3"

    monkeypatch.setattr(mgr.subprocess, "run", lambda *a, **k: FakeProc())
    with pytest.raises(RuntimeError, match="自检失败"):
        mgr.verify_soffice(exe)


def test_verify_soffice_returns_version(monkeypatch, tmp_path):
    exe = tmp_path / "soffice"
    exe.write_text("#!/bin/sh\n")

    class FakeProc:
        returncode = 0
        stdout = "LibreOffice 26.8.3.1 861effc5289d539f15c4c18d1ba8579ffd78728b\n"
        stderr = ""

    monkeypatch.setattr(mgr.subprocess, "run", lambda *a, **k: FakeProc())
    assert mgr.verify_soffice(exe).startswith("LibreOffice 26.8.3.1")
