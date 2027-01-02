"""publish_release.py 的纯函数与发版后自检（假 API 响应，不联网）。

1.66.5 那次发布 Linux 三个包没出来：发布页上看不出这是不完整版本，README 的 Linux
链接成了死链，最后靠人工 curl 才发现。这里把两件事钉住——缺平台必须在 Release 说明里
标出来；发完必须核对资产、latest 清单与 README 链接。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src", ROOT / "scripts"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import publish_release as pub  # noqa: E402


def _manifest(version: str = "1.66.5", platforms: dict | None = None) -> dict:
    platforms = platforms or {
        "windows-x64": ["OmniForm-Setup-1.66.5.exe"],
        "linux-x64": ["OmniForm-1.66.5-linux-x86_64.AppImage",
                      "OmniForm-1.66.5-linux-amd64.deb"],
        "macos-arm64": ["OmniForm-1.66.5-macos-arm64.dmg"],
    }
    return {
        "version": version,
        "platforms": {
            name: {"assets": [{"name": asset, "url": ""} for asset in assets]}
            for name, assets in platforms.items()
        },
    }


def _release(names: list[str]) -> dict:
    return {"assets": [{"name": name, "id": index} for index, name in enumerate(names)]}


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    monkeypatch.setattr(pub.time, "sleep", lambda *_: None)


def test_missing_platforms_reports_gaps_in_required_order():
    assert pub.missing_platforms({}) == ["windows-x64", "linux-x64", "macos-arm64"]
    assert pub.missing_platforms({"windows-x64": [Path("a")],
                                  "macos-arm64": [Path("b")]}) == ["linux-x64"]
    full = {name: [Path("x")] for name in pub.REQUIRED_PLATFORMS}
    assert pub.missing_platforms(full) == []


def test_incomplete_note_only_when_missing():
    notes = "打印目标 print 可用"
    assert pub.incomplete_note(notes, []) == notes
    assert pub.incomplete_note("", []) == ""

    marked = pub.incomplete_note(notes, ["linux-x64"])
    assert marked.startswith("**本版暂缺 linux-x64 的包**")
    assert marked.endswith(notes)

    empty_notes = pub.incomplete_note("", ["linux-x64", "macos-arm64"])
    assert "linux-x64、macos-arm64" in empty_notes


def test_readme_links_only_counts_this_tag():
    text = (
        "| Windows | [exe](https://github.com/u/r/releases/download/v1.66.5/"
        "OmniForm-Setup-1.66.5.exe) |\n"
        "| Linux | [AppImage](https://github.com/u/r/releases/download/v1.66.5/"
        "OmniForm-1.66.5-linux-x86_64.AppImage) |\n"
        "| 旧版 | [exe](https://github.com/u/r/releases/download/v1.66.4/"
        "OmniForm-Setup-1.66.4.exe) |\n"
    )
    links = pub.readme_links(text, "v1.66.5")
    assert len(links) == 2
    assert all("v1.66.5/" in link for link in links)
    assert links == sorted(set(links))


def test_verify_flags_missing_asset_and_bad_latest(monkeypatch, tmp_path):
    # 真实事故复现：Linux 三个包没上传，latest 清单还指着上一版。
    monkeypatch.setattr(pub, "_release_by_tag", lambda *_: _release([
        "OmniForm-Setup-1.66.5.exe", "OmniForm-1.66.5-macos-arm64.dmg",
        "update.json",
    ]))
    monkeypatch.setattr(pub, "_json_get", lambda *_: {
        "version": "1.66.4", "platforms": {"windows-x64": {}}})
    monkeypatch.setattr(pub, "_head_status", lambda *_: (False, "HTTP 404"))

    readme = tmp_path / "README.md"
    readme.write_text(
        "[exe](https://github.com/u/r/releases/download/v1.66.5/"
        "OmniForm-Setup-1.66.5.exe)\n"
        "[AppImage](https://github.com/u/r/releases/download/v1.66.5/"
        "OmniForm-1.66.5-linux-x86_64.AppImage)\n",
        encoding="utf-8")

    serious, hints = pub.verify_published("u/r", "v1.66.5", _manifest(),
                                          "token", readme=readme)
    assert any("linux-x64" in item for item in serious)
    assert not any("windows-x64" in item for item in serious)
    joined = "\n".join(hints)
    assert "1.66.4" in joined
    assert "linux-x64 这一格" in joined
    assert joined.count("README 链接不可达") == 2


def test_verify_flags_missing_manifest_asset(monkeypatch):
    monkeypatch.setattr(pub, "_release_by_tag",
                        lambda *_: _release(["OmniForm-Setup-1.66.5.exe"]))
    monkeypatch.setattr(pub, "_json_get", lambda *_: {
        "version": "1.66.5", "platforms": {"windows-x64": {}}})
    monkeypatch.setattr(pub, "_head_status", lambda *_: (True, "200"))
    serious, _ = pub.verify_published("u/r", "v1.66.5", _manifest(), "token")
    assert any("update.json" in item for item in serious)


def test_verify_clean_when_everything_matches(monkeypatch, tmp_path):
    names = ["OmniForm-Setup-1.66.5.exe",
             "OmniForm-1.66.5-linux-x86_64.AppImage",
             "OmniForm-1.66.5-linux-amd64.deb",
             "OmniForm-1.66.5-macos-arm64.dmg", "update.json"]
    monkeypatch.setattr(pub, "_release_by_tag", lambda *_: _release(names))
    monkeypatch.setattr(pub, "_json_get", lambda *_: {
        "version": "1.66.5",
        "platforms": {"windows-x64": {}, "linux-x64": {}, "macos-arm64": {}}})
    monkeypatch.setattr(pub, "_head_status", lambda *_: (True, "200"))
    readme = tmp_path / "README.md"
    readme.write_text(
        "[exe](https://github.com/u/r/releases/download/v1.66.5/"
        "OmniForm-Setup-1.66.5.exe)\n", encoding="utf-8")
    serious, hints = pub.verify_published("u/r", "v1.66.5", _manifest(),
                                          "token", readme=readme)
    assert serious == []
    assert hints == []


def test_verify_missing_release_is_serious(monkeypatch):
    monkeypatch.setattr(pub, "_release_by_tag", lambda *_: None)
    serious, _ = pub.verify_published("u/r", "v1.66.5", _manifest(), "token")
    assert any("找不到 v1.66.5" in item for item in serious)


def test_verify_reports_api_error_once(monkeypatch):
    def boom(*_args):
        raise pub.ReleaseError("GitHub API 403：rate limit")

    monkeypatch.setattr(pub, "_release_by_tag", boom)
    serious, _ = pub.verify_published("u/r", "v1.66.5", _manifest(), "token")
    assert len(serious) == 1
    assert "403" in serious[0]
