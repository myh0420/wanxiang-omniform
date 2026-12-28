"""排队取消：撤掉的任务不该再占一个 worker 跑一遍（1.65.0）。

以前只有音视频任务带取消标志，文档批次在界面上根本没有取消按钮，
批量拖错 30 个文件时只能关掉应用。现在每个任务都挂标志，队列在真正
动手前先看一眼：撤了就落终态、不调转换器、不写历史。

这里钉五件事：

1. 排队中被撤 → 转换器一次都没调；
2. 终态是 failed + common.canceled（界面按这个错误码显示「已取消」）；
3. 取消任务不进历史（不污染成功/失败统计与批量报告）；
4. 没撤的任务照旧转换、照旧进历史；
5. 标志只对当次任务有效——重试时拿到的是新标志。
"""
from __future__ import annotations

import sys
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from application.events import EventBus  # noqa: E402
from application.queue import JobQueue  # noqa: E402
from domain.model import Format, Job, Result  # noqa: E402
from infrastructure.storage import OutputStorage  # noqa: E402

checks = 0


def check(label: str, ok: bool, detail: object = "") -> None:
    global checks
    checks += 1
    if not ok:
        raise AssertionError(f"{label}：{detail}")
    print(f"  ✓ {label}")


class FakeHistory:
    def __init__(self) -> None:
        self.rows: list[dict] = []

    def record(self, payload: dict) -> None:
        self.rows.append(payload)


class SlowConverter:
    """记调用次数：验证「撤掉就不该跑」。"""

    def __init__(self, storage: OutputStorage) -> None:
        self.storage = storage
        self.calls = 0

    def target_category(self) -> str:
        return "document"

    def convert(self, job: Job) -> Result:
        self.calls += 1
        out = self.storage.plan_output(job.primary_source, "docx", category="document")
        out.write_bytes(b"new")
        return Result.success(out)


def make(tmp: Path):
    src = tmp / "src"
    src.mkdir(parents=True, exist_ok=True)
    doc = src / "稿子.txt"
    doc.write_text("民族区域自治\n", encoding="utf-8")
    storage = OutputStorage(tmp / "out")
    storage.default_dir = tmp / "out"
    return doc, storage


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-cancel-"))
    doc, storage = make(tmp)
    target = Format("docx", "document")

    print("== 1. 排队中被撤：一次都不跑 ==")
    history = FakeHistory()
    queue = JobQueue(None, EventBus(), None, storage=storage, history=history)
    event = threading.Event()
    event.set()                                  # 提交前就撤掉，等价于「还排在队里被点取消」
    job = Job(sources=[doc], target_format=target, preset={"cancel_event": event})
    converter = SlowConverter(storage)
    result = queue._run("job-c1", job, converter)
    check("转换器没被调用", converter.calls == 0, converter.calls)
    check("终态是 failed", job.status == "failed", job.status)
    check("错误码是 common.canceled", job.error_code == "common.canceled", job.error_code)
    check("结果是不 ok 且带同一个错误码",
          result.ok is False and result.error_code == "common.canceled", result.error_code)
    check("有没有落历史：没有", len(history.rows) == 0, len(history.rows))
    check("给了结束时刻（耗时能算出来）", job.finished_at is not None, job.finished_at)

    print("\n== 2. 没撤的照旧跑、照旧进历史 ==")
    history2 = FakeHistory()
    queue2 = JobQueue(None, EventBus(), None, storage=storage, history=history2)
    job2 = Job(sources=[doc], target_format=target,
               preset={"cancel_event": threading.Event()})
    converter2 = SlowConverter(storage)
    result2 = queue2._run("job-c2", job2, converter2)
    check("转换器跑了一次", converter2.calls == 1, converter2.calls)
    check("任务完成", job2.status == "done", job2.status)
    check("进了历史", len(history2.rows) == 1, len(history2.rows))

    print("\n== 3. 没有取消标志也能跑（兼容老调用方）==")
    queue3 = JobQueue(None, EventBus(), None, storage=storage)
    job3 = Job(sources=[doc], target_format=target, preset={})
    converter3 = SlowConverter(storage)
    result3 = queue3._run("job-c3", job3, converter3)
    check("照旧转换成功", result3.ok is True and job3.status == "done", job3.status)

    print("\n== 4. 标志是一次性的：重试换新标志 ==")
    from application.facade import ConversionService  # noqa: E402
    service = ConversionService(registry=None, bus=EventBus(), detector=None,
                                storage=storage)
    try:
        jid = service.convert([doc], target)
        first = service.status(jid)
        flag = first.preset.get("cancel_event") if first else None
        check("新任务带了取消标志", flag is not None, flag)
        check("重试备份里不含标志（不会被下一个任务复用）",
              "cancel_event" not in (first.retry_preset or {}), first.retry_preset)
    finally:
        service.wait_all()

    print(f"\ntest_queue_cancel：{checks} 项通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
