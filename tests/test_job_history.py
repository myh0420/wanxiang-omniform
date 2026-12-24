"""转换历史落盘：关掉软件再打开，历史与任务编号都要接得上。

三件事各自可被证伪：
1. 写进去就能读回来，且新的在前、坏行不炸；
2. 条数超上限只留尾部，文件不会被写坏（原子替换）；
3. 门面把「本次进程的任务」和「磁盘历史」合并去重，job 序号从历史最大值往上走。
"""
from __future__ import annotations

import json
from pathlib import Path

import application.facade as facade_mod
from application.facade import ConversionService
from application.queue import JobQueue
from domain.model import Format, Job
from infrastructure.job_history import HistoryStore, job_from_record, sequence_of


def _entry(job_id: str, status: str = "done", output: str | None = None,
           created_at: float = 1.0) -> dict:
    return {
        "job_id": job_id,
        "sources": [str(Path("C:/src/a.txt"))],
        "target": "pdf",
        "category": "document",
        "codec": None,
        "status": status,
        "output": output,
        "created_at": created_at,
        "started_at": created_at,
        "finished_at": created_at + 1,
        "error": None,
        "error_code": None,
        "error_params": {},
    }


def test_record_then_load_newest_first(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.record(_entry("job-1", created_at=1.0))
    store.record(_entry("job-2", created_at=2.0))

    rows = store.load()
    assert [r["job_id"] for r in rows] == ["job-2", "job-1"]
    assert rows[0]["target"] == "pdf"


def test_load_skips_broken_lines(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    path.write_text(json.dumps(_entry("job-1")) + "\n{not json\n\n",
                    encoding="utf-8")
    store = HistoryStore(path)

    rows = store.load()
    assert [r["job_id"] for r in rows] == ["job-1"]


def test_trim_keeps_tail_and_stays_readable(tmp_path: Path) -> None:
    path = tmp_path / "history.jsonl"
    store = HistoryStore(path, limit=3)
    for i in range(1, 6):
        store.record(_entry(f"job-{i}", created_at=float(i)))

    lines = [ln for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    assert len(lines) == 3
    assert [json.loads(ln)["job_id"] for ln in lines] == ["job-3", "job-4", "job-5"]
    # 落盘顺序仍是新条目追加在尾部，读出来才是新的在前
    assert [r["job_id"] for r in store.load()] == ["job-5", "job-4", "job-3"]


def test_max_sequence_and_parse(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.record(_entry("job-7"))
    store.record(_entry("job-12"))
    store.record(_entry("weird-id"))

    assert store.max_sequence() == 12
    assert sequence_of("job-42") == 42
    assert sequence_of("job-x") == 0
    assert sequence_of(None) == 0


def test_job_from_record_marks_restored(tmp_path: Path) -> None:
    job = job_from_record(_entry("job-3", status="failed", output=None))
    assert job is not None
    assert job.restored is True
    assert job.status == "failed"
    assert job.target_format.ext == "pdf"
    assert job.primary_source.name == "a.txt"
    assert job_from_record({"job_id": "job-1", "sources": []}) is None


def test_queue_writes_history_on_finish(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    queue = JobQueue(None, None, None, history=store, start_seq=4)
    assert queue._seq == 4        # 序号接着历史走，不会重号

    job = Job(sources=[Path("C:/src/a.txt")], target_format=Format("pdf", "document"),
              status="done", output=Path("C:/out/a.pdf"))
    queue._record_history("job-5", job)

    rows = store.load()
    assert len(rows) == 1
    assert rows[0]["job_id"] == "job-5"
    assert Path(rows[0]["output"]) == Path("C:/out/a.pdf")   # 分隔符随平台，别断言字面量
    assert rows[0]["status"] == "done"


def test_queue_without_history_is_noop(tmp_path: Path) -> None:
    queue = JobQueue(None, None, None)
    job = Job(sources=[Path("C:/src/a.txt")],
              target_format=Format("pdf", "document"), status="done")
    queue._record_history("job-1", job)        # 不抛就算过
    assert queue._seq == 0


class _DummyQueue:
    def __init__(self, items):
        self.items = items

    def recent(self, limit: int = 50):
        return self.items[:limit]


def _service_with(store: HistoryStore, live: list) -> ConversionService:
    svc = object.__new__(ConversionService)
    svc.queue = _DummyQueue(live)
    svc.history_store = store
    return svc


def test_history_merges_disk_and_dedupes(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.record(_entry("job-1", created_at=1.0))
    store.record(_entry("job-2", created_at=2.0))

    live_job = Job(sources=[Path("C:/src/b.txt")],
                   target_format=Format("png", "image"),
                   status="done", created_at=3.0)
    svc = _service_with(store, [("job-2", live_job)])

    merged = svc.history(10)
    ids = [jid for jid, _ in merged]
    # 内存里的 job-2 覆盖磁盘上的同名记录，磁盘上的 job-1 补进来，按时间倒序
    assert ids == ["job-2", "job-1"]
    assert merged[0][1].target_format.ext == "png"
    assert getattr(merged[1][1], "restored", False) is True


def test_history_without_store_returns_live_only(tmp_path: Path) -> None:
    live_job = Job(sources=[Path("C:/src/b.txt")],
                   target_format=Format("png", "image"), status="done")
    svc = _service_with(None, [("job-1", live_job)])
    assert [jid for jid, _ in svc.history(5)] == ["job-1"]


def test_service_initialises_sequence_from_history(tmp_path: Path) -> None:
    store = HistoryStore(tmp_path / "history.jsonl")
    store.record(_entry("job-9"))

    captured = {}

    real_queue = facade_mod.JobQueue

    def fake_queue(*args, **kwargs):
        captured.update(kwargs)
        return _DummyQueue([])

    facade_mod.JobQueue = fake_queue
    try:
        svc = ConversionService(detector=None, registry=None, bus=None,
                                history=store)
    finally:
        facade_mod.JobQueue = real_queue

    assert captured.get("start_seq") == 9
    assert svc.history_store is store
    assert real_queue is not fake_queue
