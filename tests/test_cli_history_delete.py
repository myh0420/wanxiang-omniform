"""命令行 `history --delete`：按序号删几条，不动别的记录。

以前历史只有「全清」一个出口：一批目录转完混进几条不该留的（失败的样张、
客户名的产物），想删只能整份清掉，把还想留的一起丢了。现在点名删。
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PY = sys.executable
CLI = ROOT / "src" / "interfaces" / "cli.py"

sys.path.insert(0, str(ROOT / "src"))

from infrastructure.job_history import HistoryStore, sequence_of  # noqa: E402
from interfaces.cli import _parse_sequences  # noqa: E402


def _record(seq: int, stamp: float | None = None, status: str = "done") -> dict:
    now = time.time() if stamp is None else stamp
    return {"job_id": f"job-{seq}", "sources": [f"C:/tmp/f{seq}.png"],
            "target": "webp", "category": "image", "status": status,
            "output": f"C:/tmp/f{seq}.webp", "created_at": now,
            "finished_at": now, "duration": 0.1}


def _store(tmp_path: Path, *seqs: int) -> HistoryStore:
    store = HistoryStore(tmp_path / "history.jsonl")
    for seq in seqs:
        store.record(_record(seq))
    return store


def test_parse_sequences_accepts_common_shapes():
    assert _parse_sequences(["3"]) == [3]
    assert _parse_sequences(["3,5"]) == [3, 5]
    assert _parse_sequences(["job-7"]) == [7]
    assert _parse_sequences(["2、4 6"]) == [2, 4, 6]
    assert _parse_sequences(["3", "9"]) == [3, 9]
    assert _parse_sequences(["3,3"]) == [3]          # 去重
    assert _parse_sequences(["abc", "-1", "0"]) == []  # 无效值忽略，不炸
    assert _parse_sequences([]) == []
    assert _parse_sequences(None) == []


def test_remove_drops_only_named_sequences(tmp_path):
    store = _store(tmp_path, 1, 2, 3, 4)
    removed, missing = store.remove([2, 4])
    assert removed == [2, 4]
    assert missing == []
    left = [sequence_of(rec["job_id"]) for rec in store.load(10)]
    assert sorted(left) == [1, 3]


def test_remove_reports_missing_and_keeps_file(tmp_path):
    store = _store(tmp_path, 1, 2)
    removed, missing = store.remove([2, 9])
    assert removed == [2]
    assert missing == [9]
    assert [sequence_of(rec["job_id"]) for rec in store.load(10)] == [1]


def test_remove_nothing_found_does_not_touch_file(tmp_path):
    store = _store(tmp_path, 1)
    path = store.path
    before = path.read_text(encoding="utf-8")
    removed, missing = store.remove([8])
    assert removed == [] and missing == [8]
    assert path.read_text(encoding="utf-8") == before


def test_remove_keeps_unreadable_lines(tmp_path):
    """一条读不懂的行不该被顺手洗掉：用户的记录宁可留着，也不要悄悄少一行。"""
    store = _store(tmp_path, 1)
    with store.path.open("a", encoding="utf-8") as fh:
        fh.write("{坏行\n")
    store.record(_record(2))
    removed, _ = store.remove([1])
    assert removed == [1]
    text = store.path.read_text(encoding="utf-8")
    assert "{坏行" in text
    assert "job-2" in text


def test_remove_missing_file_is_not_an_error(tmp_path):
    store = HistoryStore(tmp_path / "none.jsonl")
    assert store.remove([1]) == ([], [1])


def _run(*args: str, history: Path, config: Path, out: Path):
    env = dict(os.environ, PYTHONPATH=str(ROOT / "src"), PYTHONIOENCODING="utf-8",
               OMNIFORM_HISTORY=str(history), OMNIFORM_CONFIG=str(config),
               OMNIFORM_OUTPUT=str(out))
    return subprocess.run([PY, str(CLI), *args], cwd=ROOT, env=env,
                          capture_output=True, text=True, encoding="utf-8",
                          errors="replace", timeout=120)


def _box(tmp_path: Path) -> dict:
    out = tmp_path / "out"
    out.mkdir()
    config = tmp_path / "config.json"
    config.write_text("{}", encoding="utf-8")
    history = tmp_path / "history.jsonl"
    store = HistoryStore(history)
    for seq in (1, 2, 3):
        store.record(_record(seq))
    return {"history": history, "config": config, "out": out}


def test_cli_delete_one(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete", "2", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "已删除 1 条历史：序号 2" in proc.stdout, proc.stdout
    left = [line["job_id"] for line in HistoryStore(box["history"]).load(10)]
    assert sorted(left) == ["job-1", "job-3"]
    # 列表最左边一列必须是序号本身，否则 `--delete` 的提示等于让人猜
    listing = _run("history", **box)
    assert listing.returncode == 0, listing.stdout + listing.stderr
    rows = [line.strip() for line in listing.stdout.splitlines() if line.startswith("  ")]
    assert rows, listing.stdout
    assert [row.split()[0] for row in rows] == ["3", "1"], listing.stdout


def test_cli_delete_list_and_json(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete", "1,3", "--json", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    payload = json.loads(proc.stdout)
    assert payload["deleted"] == 2
    assert payload["sequences"] == [1, 3]
    assert payload["missing"] == []
    assert [line["job_id"] for line in HistoryStore(box["history"]).load(10)] == ["job-2"]


def test_cli_delete_unknown_sequence_exits_2(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete", "42", **box)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "没有这些序号：42" in proc.stdout, proc.stdout
    assert len(HistoryStore(box["history"]).load(10)) == 3


def test_cli_delete_accepts_job_id_prefix(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete", "job-1", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert sorted(line["job_id"] for line in HistoryStore(box["history"]).load(10)) \
        == ["job-2", "job-3"]

# —— 按条件批量删：序号会随新记录整体挪位，几百条历史不能靠一个个抄 ——


def test_cli_delete_failed_keeps_done(tmp_path):
    box = _box(tmp_path)
    store = HistoryStore(box["history"])
    store.record(_record(4, status="failed"))
    store.record(_record(5, status="failed"))
    proc = _run("history", "--delete-failed", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    left = sorted(line["job_id"] for line in HistoryStore(box["history"]).load(10))
    assert left == ["job-1", "job-2", "job-3"]


def test_cli_delete_last_n(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete-last", "2", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    # 列表最新的在前：最近两条是 3 和 2
    left = [line["job_id"] for line in HistoryStore(box["history"]).load(10)]
    assert left == ["job-1"], left


def test_cli_delete_today_skips_yesterday(tmp_path):
    box = _box(tmp_path)
    store = HistoryStore(box["history"])
    store.record(_record(9, stamp=time.time() - 86400))
    proc = _run("history", "--delete-today", **box)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    left = [line["job_id"] for line in HistoryStore(box["history"]).load(10)]
    assert left == ["job-9"], left


def test_cli_delete_filter_without_match_exits_2(tmp_path):
    box = _box(tmp_path)
    proc = _run("history", "--delete-failed", **box)
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "没有符合条件的记录" in proc.stdout, proc.stdout
    assert len(HistoryStore(box["history"]).load(10)) == 3

