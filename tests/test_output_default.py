"""默认输出目录：必须离开软件安装目录，且「文档」不可写时要能一路回退。

1.64.0 以前默认落在 `BASE_ROOT/data/output`（安装目录里）。这批改成用户目录，
但有的机器「文档」是重定向残留（存在、却 mkdir 失败），所以按可写性探测。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import bootstrap  # noqa: E402
import paths  # noqa: E402
import interfaces.web_api as wa  # noqa: E402


def test_ensure_dir_accepts_real_directory(tmp_path):
    assert paths._ensure_dir(tmp_path / "a" / "b") is True
    assert (tmp_path / "a" / "b").is_dir()
    # 探针文件不能留在产物目录里
    assert list((tmp_path / "a" / "b").iterdir()) == []


def test_ensure_dir_rejects_path_blocked_by_file(tmp_path):
    blocker = tmp_path / "docs"
    blocker.write_text("not a directory", encoding="utf-8")
    assert paths._ensure_dir(blocker / "OmniForm" / "output") is False


def test_documents_dir_returns_existing_directory():
    # Windows 上走系统已知文件夹，可能被 OneDrive 重定向；无论哪条分支都必须给出现存目录
    assert paths.documents_dir().is_dir()


def test_default_output_falls_back_when_documents_unwritable(monkeypatch, tmp_path):
    home = tmp_path / "home"
    home.mkdir()
    broken_docs = tmp_path / "docs-blocked"
    broken_docs.write_text("x", encoding="utf-8")   # 同名文件：mkdir 必然失败
    monkeypatch.delenv("OMNIFORM_OUTPUT", raising=False)
    monkeypatch.setattr(paths.Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(paths, "documents_dir", lambda: broken_docs)
    monkeypatch.setattr(paths, "BASE_ROOT", tmp_path / "install")
    monkeypatch.setattr(paths, "_local_appdata_root", lambda: tmp_path / "appdata")

    got = paths.default_output_root()
    assert "docs-blocked" not in str(got)
    assert got.is_dir()
    assert got.parent.name == "OmniForm"


def test_default_output_respects_override(monkeypatch, tmp_path):
    monkeypatch.setenv("OMNIFORM_OUTPUT", str(tmp_path / "custom"))
    assert paths.default_output_root() == tmp_path / "custom"


def test_configured_output_dir_migrates_legacy_default_when_frozen(monkeypatch, tmp_path):
    """打包版（frozen）：旧内置默认要迁到用户目录，并把新值写回配置。"""
    legacy = bootstrap._legacy_output_dir()
    fresh = tmp_path / "OmniForm" / "output"
    written: dict[str, object] = {}

    class FakeConfig:
        def get(self, key, default=None):
            if key == "output_dir":
                return written.get("output_dir", str(legacy))
            return written.get(key, default)

        def set(self, key, value):
            written[key] = value

    monkeypatch.setattr(bootstrap, "build_config", lambda: FakeConfig())
    monkeypatch.setattr(bootstrap, "default_output_root", lambda: fresh)
    monkeypatch.setattr(bootstrap.sys, "frozen", True, raising=False)
    assert bootstrap._configured_output_dir() == fresh
    assert written["output_dir"] == str(fresh)
    assert written["output_dir_migrated"] is True


def test_configured_output_dir_keeps_legacy_path_in_source_run(monkeypatch, tmp_path):
    """源码运行：用户把输出指到 data/output 就照用，不能偷偷换成别处。"""
    legacy = tmp_path / "install" / "data" / "output"
    monkeypatch.setattr(bootstrap, "_legacy_output_dir", lambda: legacy)
    monkeypatch.setattr(bootstrap, "default_output_root", lambda: tmp_path / "fresh")

    class FakeConfig:
        def get(self, key, default=None):
            return str(legacy) if key == "output_dir" else default

        def set(self, key, value):
            raise AssertionError("源码运行不该改写配置")

    monkeypatch.setattr(bootstrap, "build_config", lambda: FakeConfig())
    monkeypatch.delattr(bootstrap.sys, "frozen", raising=False)
    assert bootstrap._configured_output_dir() == legacy
    assert legacy.is_dir()


def test_build_config_respects_omniform_config_env(monkeypatch, tmp_path):
    """端到端脚本用 OMNIFORM_CONFIG 把配置指到临时文件，别污染用户真实配置。"""
    target = tmp_path / "cfg" / "config.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("OMNIFORM_CONFIG", str(target))
    store = bootstrap.build_config()
    store.set("output_dir", str(tmp_path / "out"))
    assert json.loads(target.read_text(encoding="utf-8"))["output_dir"] == str(tmp_path / "out")


def test_configured_output_dir_keeps_user_choice(monkeypatch, tmp_path):
    chosen = tmp_path / "my" / "out"

    class FakeConfig:
        def get(self, key, default=None):
            return str(chosen) if key == "output_dir" else default

    monkeypatch.setattr(bootstrap, "build_config", lambda: FakeConfig())
    monkeypatch.setattr(bootstrap, "default_output_root", lambda: tmp_path / "fresh")
    assert bootstrap._configured_output_dir() == chosen
    assert chosen.is_dir()


def test_legacy_output_dir_still_whitelisted():
    """老历史里的产物在旧的 data/output 下，预览/下载必须继续放行。"""
    roots = [Path(p).resolve() for p in wa.output_roots()]
    assert Path(wa.LEGACY_OUTPUT_DIR).resolve() in roots


def test_default_output_dir_is_outside_install_root():
    got = Path(wa.DEFAULT_OUTPUT_DIR).resolve()
    install = Path(paths.BASE_ROOT).resolve() / "data" / "output"
    if (Path(paths.BASE_ROOT).resolve() / "data").exists():
        # 只有「文档 / 主目录 / 本地应用数据都不可写」这种极端情况才允许退回安装目录
        pytest.skip("内网或容器环境，允许退到安装目录")
    assert got != install
