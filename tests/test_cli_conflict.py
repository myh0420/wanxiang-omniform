"""`--on-conflict`：本次的同名处理，临时盖掉设置页、且不写回配置。

设置页那项是「长期默认」，但同名处理恰恰每次都可能不一样：做增量要 skip，
重出一版要 overwrite，平时要 rename。以前只能改设置页、转完再改回来，
脚本里根本用不了，所以这个开关必须能单次生效、且绝不动配置。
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


def _png(path: Path, color: tuple[int, int, int] = (30, 120, 200)) -> Path:
    from PIL import Image

    Image.new("RGB", (24, 18), color).save(path)
    return path


@pytest.fixture
def box(tmp_path):
    """隔离产物目录、配置与历史：真实那份 config.json 里可能已经设了 skip。"""
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "src").mkdir()
    _png(tmp_path / "src" / "a.png")
    cfg = tmp_path / "config.json"
    cfg.write_text("{}", encoding="utf-8")
    return tmp_path, out, cfg


def _run(box, *args: str) -> subprocess.CompletedProcess:
    root, out, cfg = box
    env = dict(
        os.environ,
        PYTHONPATH=str(ROOT / "src"),
        PYTHONIOENCODING="utf-8",
        OMNIFORM_OUTPUT=str(out),
        OMNIFORM_CONFIG=str(cfg),
        OMNIFORM_HISTORY=str(root / "history.jsonl"),
    )
    return subprocess.run([PY, str(CLI), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=180)


def _existing(out: Path, **meta) -> Path:
    target = out / "a.webp"
    target.write_bytes(b"OLD-BYTES")
    return target


def test_default_keeps_old_and_writes_suffixed_copy(box):
    root, out, _ = box
    old = _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert old.read_bytes() == b"OLD-BYTES"          # 默认不覆盖
    assert (out / "a-1.webp").is_file()


def test_skip_writes_nothing_and_says_so(box):
    root, out, _ = box
    old = _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "skip")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert old.read_bytes() == b"OLD-BYTES"
    assert not (out / "a-1.webp").exists()
    assert "[跳过]" in proc.stdout, proc.stdout
    assert "[本次] 同名处理：skip" in proc.stdout, proc.stdout


def test_overwrite_replaces_instead_of_suffixing(box):
    root, out, _ = box
    old = _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "overwrite")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert old.read_bytes().startswith(b"RIFF")       # 真被换成 webp 了
    assert not (out / "a-1.webp").exists()
    assert "[注意] 本次同名处理：overwrite" in proc.stdout, proc.stdout


def test_flag_beats_config_and_config_is_untouched(box):
    root, out, cfg = box
    cfg.write_text(json.dumps({"conflict": "skip"}), encoding="utf-8")
    old = _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "rename")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert old.read_bytes() == b"OLD-BYTES"
    assert (out / "a-1.webp").is_file()               # 用本次的 rename，而非配置的 skip
    assert json.loads(cfg.read_text(encoding="utf-8"))["conflict"] == "skip"


def test_config_skip_applies_without_flag(box):
    root, out, cfg = box
    cfg.write_text(json.dumps({"conflict": "skip"}), encoding="utf-8")
    old = _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert old.read_bytes() == b"OLD-BYTES"
    assert not (out / "a-1.webp").exists()


def test_bad_mode_exits_2(box):
    root, _, _ = box
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "覆盖")
    assert proc.returncode == 2
    assert "不认识" in proc.stdout, proc.stdout


def test_json_mode_stays_parseable_and_flags_skipped(box):
    root, out, _ = box
    _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "skip", "--json")
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)          # json 模式整份都是 JSON，可以整体解析
    rows = payload["results"] if isinstance(payload, dict) else payload
    assert rows and rows[0]["skipped"] is True, proc.stdout
    assert "[本次]" not in proc.stdout               # 人读行不能污染管道


def test_dry_run_with_skip_previews_it(box):
    root, out, _ = box
    _existing(out)
    proc = _run(box, "convert", str(root / "src" / "a.png"), "webp",
                "--on-conflict", "skip", "--dry-run")
    # 增量转换的正常结局：一个都不用跑。这不是失败，脚本不该看到退出码 1
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "跳过" in proc.stdout, proc.stdout
    assert "没有新东西要转" in proc.stdout, proc.stdout


def test_watch_accepts_the_flag(box):
    root, out, _ = box
    help_text = _run(box, "watch", "--help").stdout
    assert "--on-conflict" in help_text
    assert "--on-conflict" in _run(box, "convert", "--help").stdout
