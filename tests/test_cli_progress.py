"""CLI 批量转换的 `[3/12]` 进度前缀：只加在既有的完成/失败行前，不新增第二种行。

三条约束：
1. 批量（多源）时按完成顺序编号，总数等于实际任务数；
2. 单文件转换不加前缀（否则每次多两个字符的噪音，还不说明任何事）；
3. `--json` 模式一行人读输出都不能有，否则管道里的 JSON 就被污染了。
"""
from __future__ import annotations

import json
import os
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


def _png(path: Path, color: tuple[int, int, int]) -> Path:
    from PIL import Image

    Image.new("RGB", (32, 24), color).save(path)
    return path


def test_prefix_waits_for_total():
    """任务还没提交完（total 未定）时不该猜总数，先不加前缀。"""
    progress = cli._BatchProgress()
    assert progress.prefix("j1") == ""
    progress.total = 3
    assert progress.prefix("j2") == "[2/3] "


def test_prefix_dedupes_repeated_job_id():
    """重试失败会再发一次 FAILED，同一个任务只能占一个号。"""
    progress = cli._BatchProgress()
    progress.total = 2
    assert progress.prefix("j1") == "[1/2] "
    assert progress.prefix("j1") == ""
    assert progress.prefix("j2") == "[2/2] "
    assert progress.prefix("j3") == ""      # 超出总数的事件不编号


def test_prefix_absent_without_progress():
    assert cli._batch_prefix(None, "j1") == ""


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """转换产物落在 tmp，别写进真实产物目录。"""
    out = tmp_path / "out"
    out.mkdir()
    monkeypatch.setenv("OMNIFORM_OUTPUT", str(out))
    monkeypatch.setenv("OMNIFORM_HISTORY", str(tmp_path / "history.jsonl"))
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    for index in range(3):
        _png(src_dir / f"p{index}.png", (40 * index % 255, 90, 150))
    return src_dir, out


def _run(*args: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8")
    return subprocess.run([PY, str(CLI), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def test_batch_prints_numbered_lines(sandbox):
    src_dir, out = sandbox
    proc = _run("convert", str(src_dir), "webp")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    numbered = [line for line in proc.stdout.splitlines() if line.startswith("[")]
    prefix = [line for line in numbered if line.startswith("[1/3]")]
    assert len(prefix) == 1, proc.stdout
    assert "[3/3]" in proc.stdout, proc.stdout
    # 三个任务恰好三条带前缀的行，不多不少
    tagged = [line for line in numbered if line.split("]")[0].count("/") == 1]
    assert len(tagged) == 3, proc.stdout
    assert len(list(out.glob("*.webp"))) == 3


def test_single_file_has_no_prefix(sandbox):
    src_dir, _ = sandbox
    proc = _run("convert", str(src_dir / "p0.png"), "webp")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "[1/1]" not in proc.stdout
    assert any(line.startswith("[完成]") for line in proc.stdout.splitlines()), proc.stdout


def test_json_mode_stays_clean(sandbox):
    """`--json` 时连完成行都不打：输出必须是能直接喂给脚本的 JSON。"""
    src_dir, _ = sandbox
    proc = _run("convert", str(src_dir), "webp", "--json")
    assert proc.returncode == 0, proc.stderr
    payload = json.loads(proc.stdout)
    assert len(payload["results"]) == 3
    assert all(row["status"] == "done" for row in payload["results"])
    assert "[完成]" not in proc.stdout
