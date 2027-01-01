"""默认输出目录：必须离开软件安装目录与系统盘，且「文档」不可写时要能一路回退。

1.64.0 以前默认落在 `BASE_ROOT/data/output`（安装目录里）。之后改成用户目录，
但有的机器「文档」是重定向残留（存在、却 mkdir 失败），所以按可写性探测。
这一版再把非系统盘排在最前：产物几个 GB，不该堆在装系统的盘上。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

import bootstrap  # noqa: E402
import interfaces.web_api as wa  # noqa: E402
import paths  # noqa: E402


@pytest.fixture(autouse=True)
def _clean_output_env(monkeypatch):
    """本文件测的就是「配置/默认目录怎么算」。

    `tests/conftest.py` 为了不把产物写进用户目录，收集前就设了 `OMNIFORM_OUTPUT`
    （它压过配置与默认值）；这里必须清掉，否则测的是那个隔离变量而不是被测逻辑。
    工作根同理：机器上真设了 `OMNIFORM_WORK_ROOT` 时，「只有一块系统盘 → 没有
    候选」那条断言会被它顶掉，测的就不是盘符逻辑了。
    """
    monkeypatch.delenv("OMNIFORM_OUTPUT", raising=False)
    monkeypatch.delenv("OMNIFORM_WORK_ROOT", raising=False)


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


def test_windows_drives_skips_the_system_drive(monkeypatch):
    """系统盘（C）不参与候选，盘符必须带反斜杠（`Path("D:")` 会变成相对路径）。"""
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("SystemDrive", "C:")
    monkeypatch.setattr(paths.os, "listdrives", lambda: ["C:\\", "D:\\", "E:\\"],
                        raising=False)
    assert paths._windows_drives() == ["D:\\", "E:\\"]


def test_windows_drives_empty_without_extra_disks(monkeypatch):
    """只有一块系统盘：没有候选，直接退回用户目录那条链，不能因此报错。"""
    monkeypatch.setattr(paths.sys, "platform", "win32")
    monkeypatch.setenv("SystemDrive", "C:")
    monkeypatch.setattr(paths.os, "listdrives", lambda: ["C:\\"], raising=False)
    assert paths._windows_drives() == []
    assert paths._secondary_output_candidates() == []


def test_windows_drives_never_leak_on_other_platforms():
    if sys.platform.startswith("win"):
        pytest.skip("这条只在非 Windows 上验证「不返回盘符」")
    assert paths._windows_drives() == []


def test_work_root_env_comes_first(monkeypatch, tmp_path):
    """设了 OMNIFORM_WORK_ROOT 就把产物收进它的 OmniForm/output 下，且排在最前。"""
    drive_a = tmp_path / "A"
    root = tmp_path / "工作根"
    root.mkdir()
    monkeypatch.setenv("OMNIFORM_WORK_ROOT", str(root))
    monkeypatch.setattr(paths, "_windows_drives", lambda: [str(drive_a)])
    got = paths._secondary_output_candidates()
    assert got[0] == root / "OmniForm" / "output"
    assert got[1] == drive_a / "OmniForm" / "output"


def test_secondary_candidates_are_plain_drive_folders(monkeypatch, tmp_path):
    """没设工作根时就是每块额外盘上的 OmniForm/output，不再去猜某个固定目录。"""
    drive_a = tmp_path / "A"
    drive_b = tmp_path / "B"
    monkeypatch.delenv("OMNIFORM_WORK_ROOT", raising=False)
    monkeypatch.setattr(paths, "_windows_drives", lambda: [str(drive_a), str(drive_b)])
    got = paths._secondary_output_candidates()
    assert got == [drive_a / "OmniForm" / "output", drive_b / "OmniForm" / "output"]


def test_blank_work_root_is_ignored(monkeypatch, tmp_path):
    """空字符串/纯空格不该造出「相对路径的工作根」，等同没设。"""
    drive_a = tmp_path / "A"
    monkeypatch.setattr(paths, "_windows_drives", lambda: [str(drive_a)])
    for blank in ("", "   "):
        monkeypatch.setenv("OMNIFORM_WORK_ROOT", blank)
        assert paths._secondary_output_candidates() == [
            drive_a / "OmniForm" / "output"]


def test_default_output_prefers_secondary_drive_over_documents(monkeypatch, tmp_path):
    """「文档」明明可写，也先给非系统盘：别让 C 盘被产物塞满。"""
    docs = tmp_path / "docs"
    docs.mkdir()
    spare = tmp_path / "E" / "OmniForm" / "output"
    monkeypatch.delenv("OMNIFORM_OUTPUT", raising=False)
    monkeypatch.setattr(paths, "documents_dir", lambda: docs)
    monkeypatch.setattr(paths, "_secondary_output_candidates", lambda: [spare])
    assert paths.default_output_root() == spare
    assert spare.is_dir()


def test_default_output_falls_back_when_secondary_drive_unwritable(monkeypatch, tmp_path):
    """候选盘不可写（只读 U 盘、BitLocker 锁着）就继续往下试，不能卡在那里。"""
    docs = tmp_path / "docs"
    docs.mkdir()
    blocked = tmp_path / "blocked"
    blocked.write_text("x", encoding="utf-8")        # 同名文件：mkdir 必然失败
    monkeypatch.delenv("OMNIFORM_OUTPUT", raising=False)
    monkeypatch.setattr(paths, "_secondary_output_candidates",
                        lambda: [blocked / "OmniForm" / "output"])
    monkeypatch.setattr(paths, "documents_dir", lambda: docs)
    got = paths.default_output_root()
    assert got == docs / "OmniForm" / "output"
    assert got.is_dir()


def test_configured_output_dir_migrates_legacy_default(monkeypatch, tmp_path):
    """旧内置默认（安装目录里的 data/output）迁到新默认，并把新值写回配置。"""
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
    assert bootstrap._configured_output_dir() == fresh
    assert written["output_dir"] == str(fresh)
    assert written["output_dir_migrated"] is True


def test_configured_output_dir_migrates_legacy_in_source_run_too(monkeypatch, tmp_path):
    """源码运行也迁：`data/output` 就在仓库里，产物混在代码树里不是用户要的。"""
    legacy = tmp_path / "install" / "data" / "output"
    fresh = tmp_path / "fresh"
    written: dict[str, object] = {}

    class FakeConfig:
        def get(self, key, default=None):
            if key == "output_dir":
                return written.get("output_dir", str(legacy))
            return written.get(key, default)

        def set(self, key, value):
            written[key] = value

    monkeypatch.setattr(bootstrap, "_legacy_output_dir", lambda: legacy)
    monkeypatch.setattr(bootstrap, "default_output_root", lambda: fresh)
    monkeypatch.setattr(bootstrap, "build_config", lambda: FakeConfig())
    monkeypatch.delattr(bootstrap.sys, "frozen", raising=False)
    assert bootstrap._configured_output_dir() == fresh
    assert written["output_dir"] == str(fresh)
    assert written["output_dir_migrated"] is True


def test_configured_output_dir_respects_legacy_after_migration(monkeypatch, tmp_path):
    """迁过一次后用户又指回旧路径：照用，不再反复改写。"""
    legacy = tmp_path / "install" / "data" / "output"

    class FakeConfig:
        def get(self, key, default=None):
            if key == "output_dir":
                return str(legacy)
            if key == "output_dir_migrated":
                return True
            return default

        def set(self, key, value):
            raise AssertionError("已迁移过就不该再改配置")

    monkeypatch.setattr(bootstrap, "_legacy_output_dir", lambda: legacy)
    monkeypatch.setattr(bootstrap, "default_output_root", lambda: tmp_path / "fresh")
    monkeypatch.setattr(bootstrap, "build_config", lambda: FakeConfig())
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
