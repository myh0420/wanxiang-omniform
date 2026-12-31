"""按改动文件挑测试：省掉四五十分钟全量，但绝不能省掉该跑的。

这个脚本的价值全在「诚实」二字上：挑多了只是慢一点，挑漏了就是把真出问题的
场景放过去。所以用例除了「该挑中的挑中了」，还要钉住两件事——扇出面宽的改动
必须建议全量；有改动文件没有任何测试提到它时，也必须建议全量，而不是安静地给
一张短清单。
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import pick_tests as picker  # noqa: E402

INDEX = {
    "test_smoke.py": "import interfaces.cli\n",
    "test_job_history.py": "from infrastructure.job_history import HistoryStore\n",
    "test_cli_history_delete.py": "from infrastructure.job_history import sequence_of\n",
    "test_paths_unrelated.py": "from domain.model import Format\n",
    "test_suites.py": 'SUITES = ["test_job_note.py", "test_media.py"]\n',
    "test_job_note.py": "#!/usr/bin/env python\nimport infrastructure.job_history\n",
    "test_media.py": "import subprocess\n",
}


def test_module_tokens_for_package_module():
    tokens = picker.module_tokens("src/infrastructure/job_history.py")
    assert tokens == ["infrastructure.job_history", "job_history"]


def test_module_tokens_for_root_module():
    assert picker.module_tokens("src/paths.py") == ["paths"]


def test_module_tokens_for_package_init():
    assert picker.module_tokens("src/infrastructure/__init__.py") == ["infrastructure"]


def test_module_tokens_ignore_non_source():
    assert picker.module_tokens("docs/命令行手册.md") == []
    assert picker.module_tokens("tests/test_job_history.py") == []


def test_mentions_respects_word_boundaries():
    assert picker._mentions("from infrastructure.job_history import x", "job_history")
    assert not picker._mentions("subjob_historyx = 1", "job_history")
    assert not picker._mentions("filepaths = 1", "paths")


def test_picks_tests_that_mention_the_module():
    result = picker.pick(["src/infrastructure/job_history.py"], INDEX)
    assert result["picked"][0] == "test_smoke.py"          # 兜底永远在最前
    assert "test_job_history.py" in result["picked"]
    assert "test_cli_history_delete.py" in result["picked"]
    assert "test_paths_unrelated.py" not in result["picked"]
    assert result["full_hint"] == ""
    assert [node for node in result["suites"]] == ["test_suite[test_job_note]"]


def test_changed_test_file_picks_itself():
    result = picker.pick(["tests/test_job_history.py"], INDEX)
    assert "test_job_history.py" in result["picked"]
    assert any("本身" in hit["reason"] for hit in result["hits"])


def test_fanout_file_forces_full_run():
    result = picker.pick(["src/paths.py"], INDEX)
    assert "src/paths.py" in result["fanout"]
    assert "全量" in result["full_hint"]


def test_uncovered_source_forces_full_run():
    result = picker.pick(["src/application/auto_dispatch.py"], INDEX)
    assert result["uncovered"] == ["src/application/auto_dispatch.py"]
    assert "没覆盖" in result["full_hint"]
    assert "全量" in result["full_hint"]


def test_docs_only_change_runs_just_smoke():
    result = picker.pick(["README.md", "docs/命令行手册.md"], INDEX)
    assert result["picked"] == ["test_smoke.py"]
    assert result["code_changed"] is False
    text = picker.render(result, explain=False)
    assert "只动了文档" in text


def test_locale_change_asks_for_locale_check():
    result = picker.pick(["locales/zh-CN/messages.json"], INDEX)
    assert result["locale_changed"] is True
    assert "locales_tool.py check" in picker.render(result, explain=False)


def test_no_changes_means_nothing_to_run():
    result = picker.pick([], INDEX)
    text = picker.render(result, explain=False)
    assert "没有改动" in text
    assert picker.command_for(result) == []


def test_command_and_render_are_pasteable():
    result = picker.pick(["src/infrastructure/job_history.py"], INDEX)
    cmd = picker.command_for(result)
    assert cmd[1:3] == ["-m", "pytest"]
    assert "tests/test_job_history.py" in cmd
    assert "tests/test_suites.py::test_suite[test_job_note]" in cmd
    text = picker.render(result, explain=True)
    assert "python -m pytest" in text        # 不能粘成 python-m pytest
    assert "提到 infrastructure.job_history" in text


def test_unknown_test_names_are_dropped():
    """索引里没有的文件不能出现在命令里：那样 pytest 会直接报找不到。"""
    result = picker.pick(["tests/test_not_in_index.py"], INDEX)
    assert result["picked"] == ["test_smoke.py"]


if __name__ == "__main__":
    raise SystemExit(pytest.main([__file__, "-q"]))
