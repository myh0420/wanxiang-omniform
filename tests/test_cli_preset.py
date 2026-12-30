"""命令行套用界面预设（「我的快捷」）：翻译规则、目标剥离、错误口径。

网页里存好的一套参数（目标 + 质量 + 编码档位 + 字体子集 + 高级参数），
命令行以前完全用不上——同一个工具换个入口就得把十几个参数重打一遍。
这三组用例盯住：预设怎么翻译、命令行怎么覆盖、省略目标时位置参数怎么剥。
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
CLI = ROOT / "src" / "interfaces" / "cli.py"

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "src" / "interfaces"))

import cli  # noqa: E402


def test_payload_translates_quality_profile_and_options():
    entry = {"name": "网页压缩", "target": "webp", "quality": 72,
             "profile": "web", "font_subset": " U+4E00-9FFF ",
             "options": json.dumps({"max_edge": 1600, "nup": 2})}
    payload = cli.preset_payload(entry)
    assert payload["quality"] == 72
    assert payload["profile"] == "web"
    assert payload["font_subset"] == "U+4E00-9FFF"
    assert payload["max_edge"] == 1600
    assert payload["nup"] == 2


def test_payload_clamps_and_falls_back():
    """手改过 config 也别崩：质量钳到 1-100，未知档位退回 compat。"""
    payload = cli.preset_payload({"quality": 999, "profile": "turbo"})
    assert payload["quality"] == 100
    assert payload["profile"] == "compat"
    assert cli.preset_payload({"quality": "x"}).get("font_subset") is None


def test_payload_rejects_broken_options_and_internal_keys():
    with pytest.raises(ValueError):
        cli.preset_payload({"options": "{not json"})
    with pytest.raises(ValueError):
        cli.preset_payload({"options": "[1, 2]"})
    # 内部键（上传目录、产物命名这类）不许从预设里带进转换
    with pytest.raises(ValueError):
        cli.preset_payload({"options": json.dumps({"upload_dir": "C:\\temp"})})


def test_find_preset_matches_ignoring_case_and_space(monkeypatch):
    entries = [{"name": "网页压缩", "target": "webp"},
               {"name": "Compact Web", "target": "webp"}]
    monkeypatch.setattr(cli, "cli_presets", lambda: entries)
    assert cli.find_preset(" 网页压缩 ")["target"] == "webp"
    assert cli.find_preset("compact web")["name"] == "Compact Web"
    assert cli.find_preset("没有这套") is None
    assert cli.find_preset("") is None


def test_looks_like_target():
    """末尾那个位置参数：像格式名才当目标，像路径一律当源文件。"""
    for raw in ("webp", "pdf", "tar.gz", "zip-split", "auto"):
        assert cli._looks_like_target(raw), raw
    for raw in ("", ".", "C:\\a\\b.png", "a/b.png", "my file.png",
                "一个超长的文件名不该被当成格式名而丢掉.png"):
        assert not cli._looks_like_target(raw), raw


def test_presets_json_lists_entries(monkeypatch, capsys):
    entries = [{"name": "网页压缩", "target": "webp", "quality": 72,
                "profile": "web", "pinned": True}]
    monkeypatch.setattr(cli, "cli_presets", lambda: entries)
    cli.cmd_presets(argparse.Namespace(json=True, language="zh-CN"))
    payload = json.loads(capsys.readouterr().out)
    assert payload["presets"] == entries


def test_presets_text_marks_pinned(monkeypatch, capsys):
    entries = [{"name": "网页压缩", "target": "webp", "quality": 72,
                "profile": "web", "pinned": True},
               {"name": "省空间", "target": "webp", "quality": 60}]
    monkeypatch.setattr(cli, "cli_presets", lambda: entries)
    cli.cmd_presets(argparse.Namespace(json=False, language="zh-CN"))
    text = capsys.readouterr().out
    assert "共 2 套预设" in text and "1 套置顶" in text
    assert "★ 网页压缩 → webp" in text
    assert "  省空间 → webp" in text


def _run(*args: str) -> subprocess.CompletedProcess:
    import os
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
    return subprocess.run([PY, str(CLI), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def test_unknown_preset_exits_2(tmp_path):
    """名字打错时把现有名字列出来，退出码 2（不是 1：不是转换失败）。"""
    src = tmp_path / "a.png"
    from PIL import Image
    Image.new("RGB", (16, 16), (10, 20, 30)).save(src)
    proc = _run("convert", str(src), "--preset", "绝对不存在的预设名")
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "找不到预设" in proc.stdout


def test_missing_target_exits_2(tmp_path):
    src = tmp_path / "a.png"
    from PIL import Image
    Image.new("RGB", (16, 16), (10, 20, 30)).save(src)
    proc = _run("convert", str(src))
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "缺目标格式" in proc.stdout
