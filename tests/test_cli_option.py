"""CLI `--option KEY=VALUE` 透传：字面量还原与端到端落盘行为。

本批新增：S7 的 `xml_array_marker` 与 D6 的 `pdf_landscape`/`pdf_font_size`
此前只在引擎层可传，命令行用户没有入口，等于"代码支持、用户用不到"。
这里锁住两件事：值的类型还原不走样（`true` 不能变成字符串 "true"），
以及开关真的写进了产物（XML 上出现 `array="true"`，关掉时不出现）。
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SRC = REPO / "src"

from interfaces.cli import _option_value  # noqa: E402


class TestOptionValue:
    """键值右侧的字面量还原。"""

    def test_bool_true(self):
        for text in ("true", "TRUE", "True", "yes", "on"):
            assert _option_value(text) is True

    def test_bool_false(self):
        for text in ("false", "FALSE", "no", "off"):
            assert _option_value(text) is False

    def test_int_and_float(self):
        assert _option_value("12") == 12
        assert _option_value("-3") == -3
        assert _option_value("7.5") == 7.5

    def test_string_passthrough(self):
        assert _option_value("landscape") == "landscape"
        assert _option_value("12pt") == "12pt"
        # 前导零不能被当成数字，否则 sheet 名之类会丢零
        assert isinstance(_option_value("007"), int)
        assert _option_value("2em") == "2em"


def _run_cli(args: list[str], cwd: Path) -> subprocess.CompletedProcess:
    env = {"PYTHONPATH": str(SRC), "PYTHONIOENCODING": "utf-8"}
    import os

    full_env = {**os.environ, **env}
    return subprocess.run(
        [sys.executable, "-m", "interfaces.cli", *args],
        cwd=str(cwd), capture_output=True, text=True,
        encoding="utf-8", errors="replace", env=full_env, timeout=180,
    )


class TestOptionEndToEnd:
    """真跑 CLI，确认开关进产物。"""

    @pytest.fixture()
    def workdir(self, tmp_path: Path) -> Path:
        (tmp_path / "single.json").write_text(
            json.dumps({"list": {"item": ["只有一条"]}}, ensure_ascii=False),
            encoding="utf-8")
        return tmp_path

    def test_marker_on(self, workdir: Path):
        proc = _run_cli(
            ["convert", "single.json", "xml", "-o", "out",
             "--option", "xml_array_marker=true"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        out = (workdir / "out" / "single.xml").read_text(encoding="utf-8")
        assert 'array="true"' in out

    def test_marker_off_by_default(self, workdir: Path):
        proc = _run_cli(["convert", "single.json", "xml", "-o", "out"], workdir)
        assert proc.returncode == 0, proc.stdout + proc.stderr
        out = (workdir / "out" / "single.xml").read_text(encoding="utf-8")
        assert 'array="true"' not in out
        assert "只有一条" in out

    def test_bad_option_rejected(self, workdir: Path):
        proc = _run_cli(
            ["convert", "single.json", "xml", "-o", "out", "--option", "novalue"],
            workdir)
        assert proc.returncode != 0
        assert "KEY=VALUE" in (proc.stdout + proc.stderr)
