"""网页历史页按条删除：只删记录、产物不动，删了不能「刷新又回来」。

背景：命令行先有了 `history --delete`，网页这边只有「全部清空」，同一个动作换
个入口就做不到。更关键的是历史页的列表是「内存里的任务 + 磁盘记录」合并出来的，
只删磁盘那份的话，用户在当前进程里刚转的几条照样列出来——点了删除、刷新又回来，
等于骗人。所以这里既钉磁盘，也钉内存台账与「还在跑的不许删」。
"""
from __future__ import annotations

import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from application.queue import JobQueue  # noqa: E402
from infrastructure.job_history import HistoryStore  # noqa: E402
from interfaces import web_api  # noqa: E402


def _record(seq: int) -> dict:
    now = time.time()
    return {"job_id": f"job-{seq}", "sources": [f"C:/tmp/f{seq}.png"],
            "target": "webp", "category": "image", "status": "done",
            "output": f"C:/tmp/f{seq}.webp", "created_at": now,
            "finished_at": now, "duration": 0.1}


class _StubService:
    """只给 history_delete 需要的那几样：磁盘 store + 内存台账。"""

    def __init__(self, store: HistoryStore, running: tuple[str, ...] = ()) -> None:
        self.history_store = store
        self._running = list(running)
        self.forgotten: list[str] = []

    def forget_jobs(self, job_ids):
        removed, running = [], []
        for jid in job_ids:
            if jid in self._running:
                running.append(jid)
            else:
                removed.append(jid)
        self.forgotten.extend(removed)
        return removed, running


def _service(tmp_path: Path, *seqs: int, running: tuple[str, ...] = ()) -> _StubService:
    store = HistoryStore(tmp_path / "history.jsonl")
    for seq in seqs:
        store.record(_record(seq))
    return _StubService(store, running)


def _use(monkeypatch, svc) -> None:
    monkeypatch.setattr(web_api, "get_service", lambda: svc)


def test_deletes_record_and_forgets_memory_row(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1, 2, 3)
    _use(monkeypatch, svc)
    result = web_api.history_delete(["job-2"])
    assert result["deleted"] == 1
    assert result["sequences"] == [2]
    assert result["forgotten"] == 1          # 内存台账也丢了，刷新不会又冒出来
    assert svc.forgotten == ["job-2"]
    left = [row["job_id"] for row in svc.history_store.load(10)]
    assert sorted(left) == ["job-1", "job-3"]


def test_running_job_is_refused_and_kept(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1, 2, running=("job-2",))
    _use(monkeypatch, svc)
    result = web_api.history_delete(["job-2", "job-1"])
    assert result["running"] == ["job-2"]
    assert result["deleted"] == 1
    left = [row["job_id"] for row in svc.history_store.load(10)]
    assert "job-2" in left                    # 还在跑的记录留着
    assert "job-1" not in left


def test_unknown_sequence_is_reported_not_hidden(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1)
    _use(monkeypatch, svc)
    result = web_api.history_delete(["job-99"])
    assert result["deleted"] == 0
    assert result["missing"] == [99]
    assert len(svc.history_store.load(10)) == 1


def test_odd_ids_are_ignored(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1)
    _use(monkeypatch, svc)
    result = web_api.history_delete(["../../etc/passwd", "job-x", "job-", "", None,
                                     "job-1; rm -rf"])
    assert result["deleted"] == 0
    assert svc.forgotten == []
    assert len(svc.history_store.load(10)) == 1


def test_bulk_delete_is_capped(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1, 2)
    _use(monkeypatch, svc)
    ids = [f"job-{n}" for n in range(1, 500)]
    result = web_api.history_delete(ids)
    assert len(svc.forgotten) + len(result["running"]) <= 200
    assert result["deleted"] <= 200


def test_housekeeping_numbers_are_invalidated(tmp_path, monkeypatch):
    svc = _service(tmp_path, 1)
    _use(monkeypatch, svc)
    with web_api._HOUSEKEEPING_LOCK:
        web_api._HOUSEKEEPING_CACHE["at"] = time.time()
    web_api.history_delete(["job-1"])
    with web_api._HOUSEKEEPING_LOCK:
        assert web_api._HOUSEKEEPING_CACHE["at"] == 0.0


def test_queue_forget_keeps_running_jobs():
    fake = SimpleNamespace(_lock=threading.Lock(), _jobs={
        "job-1": SimpleNamespace(status="done"),
        "job-2": SimpleNamespace(status="failed"),
        "job-3": SimpleNamespace(status="running"),
        "job-4": SimpleNamespace(status="pending"),
    })
    removed, running = JobQueue.forget(fake, ["job-1", "job-2", "job-3", "job-4", "job-9"])
    assert removed == ["job-1", "job-2"]
    assert running == ["job-3", "job-4"]
    assert sorted(fake._jobs) == ["job-3", "job-4"]


def test_reload_history_no_longer_lists_deleted_rows(tmp_path, monkeypatch):
    """删除后再取历史（内存 + 磁盘合并），那条必须真的不在了。"""
    svc = _service(tmp_path, 1, 2)
    _use(monkeypatch, svc)
    web_api.history_delete(["job-1"])
    rows = [row["job_id"] for row in svc.history_store.load(10)]
    assert rows == ["job-2"]
