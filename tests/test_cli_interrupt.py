"""Ctrl+C 之后能不能收干净：取消请求只落在没终态的任务上，
汇总里「取消」和「失败」必须分开算。

按 Ctrl+C 直接让进程死掉的话，后台正在写的文档任务会留下半截产物，
用户既不知道哪些是完整的，也不知道哪些根本没开始——所以中断要先请求
取消（排队的不再开跑、媒体任务终止并清理半成品），再等收尾。
"""
import io
import sys
import threading
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.report import Report, ReportRow, row_from_job  # noqa: E402
from interfaces import cli  # noqa: E402


def make_job(status="running", *, error_code=None, sources=("a.png",)):
    return SimpleNamespace(
        status=status,
        preset={"cancel_event": threading.Event()},
        error_code=error_code,
        error="已取消" if error_code == "common.canceled" else None,
        output=None,
        sources=[Path(s) for s in sources],
        primary_source=Path(sources[0]),
        target_format=SimpleNamespace(ext="webp"),
        started_at=None,
        finished_at=None,
    )


class FakeService:
    def __init__(self, jobs):
        self.jobs = jobs

    def status(self, jid):
        return self.jobs.get(jid)


class CancelPendingTest(unittest.TestCase):
    def test_sets_only_unfinished(self):
        running = make_job("running")
        queued = make_job("pending")
        done = make_job("done")
        failed = make_job("failed")
        svc = FakeService({"a": running, "b": queued, "c": done, "d": failed})
        count = cli.cancel_pending(svc, ["a", "b", "c", "d", "missing"])
        self.assertEqual(count, 2)
        self.assertTrue(running.preset["cancel_event"].is_set())
        self.assertTrue(queued.preset["cancel_event"].is_set())
        self.assertFalse(done.preset["cancel_event"].is_set())
        self.assertFalse(failed.preset["cancel_event"].is_set())

    def test_skips_jobs_without_event(self):
        job = make_job("running")
        job.preset = {}
        svc = FakeService({"a": job})
        self.assertEqual(cli.cancel_pending(svc, ["a"]), 0)

    def test_unknown_job_is_ignored(self):
        self.assertEqual(cli.cancel_pending(FakeService({}), ["ghost"]), 0)


class CanceledKindTest(unittest.TestCase):
    def test_failed_with_cancel_code_counts_as_canceled(self):
        job = make_job("failed", error_code="common.canceled")
        self.assertEqual(row_from_job("j1", job).kind, "canceled")

    def test_real_failure_stays_failed(self):
        job = make_job("failed", error_code="io.operation_failed")
        self.assertEqual(row_from_job("j1", job).kind, "failed")

    def test_summary_counts_canceled(self):
        report = Report(rows=[
            ReportRow(source="a.png", kind="done"),
            ReportRow(source="b.png", kind="canceled"),
            ReportRow(source="c.png", kind="canceled"),
        ])
        s = report.summary()
        self.assertEqual((s["total"], s["done"], s["canceled"]), (3, 1, 2))


class SummaryPrintTest(unittest.TestCase):
    def summary_text(self, kinds):
        report = Report(rows=[ReportRow(source=f"f{i}.png", kind=kind)
                              for i, kind in enumerate(kinds)])
        buf = io.StringIO()
        with redirect_stdout(buf):
            cli._print_batch_summary(report, "zh-CN")
        return buf.getvalue()

    def test_canceled_listed_separately(self):
        out = self.summary_text(["done", "canceled", "failed"])
        self.assertIn("取消 1", out)
        self.assertIn("失败 1", out)
        self.assertIn("取消：f1.png", out)
        self.assertIn("失败：f2.png", out)
        # 取消的不能被写进「失败：」那一行
        self.assertNotIn("失败：f1.png", out)

    def test_no_cancel_keeps_zero_in_summary(self):
        out = self.summary_text(["done", "done"])
        self.assertIn("取消 0", out)


if __name__ == "__main__":
    unittest.main()
