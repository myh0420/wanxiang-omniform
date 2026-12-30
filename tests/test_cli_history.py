# -*- coding: utf-8 -*-
"""命令行 history 与 dry-run 计划报告的用例。

历史记录以前只有网页能看，命令行只能靠终端滚动条猜；`--dry-run` 的
计划也只能屏幕上瞄一眼。这两个出口都是给批量转完复盘用的，必须能
稳定成表，所以单独测。
"""
from __future__ import annotations

import io
import json
import sys
import tempfile
import time
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from interfaces import cli  # noqa: E402


def make_job(status="done", *, sources=("a.png",), ext="webp",
             output=None, error=None, when=None):
    stamp = time.time() if when is None else when
    return SimpleNamespace(
        sources=list(sources),
        primary_source=Path(sources[0]) if sources else None,
        target_format=SimpleNamespace(ext=ext),
        status=status,
        output=output,
        error=error,
        error_code="io.operation_failed" if error else None,
        finished_at=stamp if status != "running" else None,
        created_at=stamp,
        started_at=stamp,
        duration=0.5,
    )


class FakeService:
    def __init__(self, rows):
        self._rows = list(rows)

    def history(self, limit):
        return self._rows[:limit]


def run_history(rows, **flags):
    """把 cmd_history 跑在假服务上，返回 (stdout, exit_code)。"""
    args = SimpleNamespace(
        limit=flags.get("limit", 20),
        failed=flags.get("failed", False),
        today=flags.get("today", False),
        json=flags.get("json", False),
        language=flags.get("language", "zh-CN"),
    )
    original = cli._service_from_args
    cli._service_from_args = lambda _a: FakeService(rows)
    buf = io.StringIO()
    try:
        with redirect_stdout(buf):
            cli.cmd_history(args)
    finally:
        cli._service_from_args = original
    return buf.getvalue()


class HistoryCommandTest(unittest.TestCase):
    def test_empty_state(self):
        out = run_history([])
        self.assertIn("没有历史记录", out)

    def test_rows_newest_first_with_state(self):
        now = time.time()
        rows = [("job-2", make_job("failed", sources=("broken.png",),
                                   output=None, error="Pillow 转换出错", when=now)),
                ("job-1", make_job("done", output="E:/out/a.webp", when=now - 5))]
        out = run_history(rows)
        self.assertIn("失败", out)
        self.assertIn("broken.png", out)
        self.assertIn("成功", out)
        self.assertIn("E:/out/a.webp", out)
        # 失败行先出现（时间倒序）
        self.assertLess(out.index("broken.png"), out.index("a.png"))

    def test_failed_filter(self):
        rows = [("job-2", make_job("failed", sources=("bad.png",), error="坏图")),
                ("job-1", make_job("done", output="ok.webp"))]
        out = run_history(rows, failed=True)
        self.assertIn("bad.png", out)
        self.assertNotIn("ok.webp", out)

    def test_multi_source_shows_count(self):
        job = make_job("done", sources=("a.png", "b.png", "c.png"), output="x.webp")
        out = run_history([("job-1", job)])
        self.assertIn("a.png 等 3 个", out)

    def test_limit(self):
        rows = [("job-%d" % i, make_job("done", sources=("f%d.png" % i,),
                                        output="o%d.webp" % i))
                for i in range(5)]
        out = run_history(rows, limit=2)
        self.assertIn("最近 2 条", out)
        self.assertIn("f0.png", out)
        self.assertNotIn("f2.png", out)

    def test_json_shape(self):
        rows = [("job-1", make_job("done", output="a.webp"))]
        payload = json.loads(run_history(rows, json=True))
        self.assertEqual(len(payload["results"]), 1)
        row = payload["results"][0]
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["target"], "webp")
        self.assertIn("error_code", row)

    def test_state_fallback_for_unknown(self):
        self.assertEqual(cli._history_state("zh-CN", "queued"), "进行中")
        self.assertEqual(cli._history_state("zh-CN", "failed"), "失败")

    def test_when_formats_or_degrades(self):
        self.assertRegex(cli._history_when(make_job()), r"^\d\d-\d\d \d\d:\d\d:\d\d$")
        self.assertEqual(cli._history_when(SimpleNamespace(finished_at=None,
                                                           created_at=None)), "--")


class PlanReportTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="omniform_plan_"))

    def test_markdown_rows(self):
        path = cli.write_plan_report(
            self.tmp / "plan.md",
            [(Path("a.png"), "webp")],
            [(Path("weird.xyz"), "xyz", "unknown_type")],
            "zh-CN")
        text = path.read_text(encoding="utf-8")
        self.assertIn("| 源 | 目标 | 状态 | 备注 |", text)
        self.assertIn("| a.png | webp | 计划 |", text)
        self.assertIn("weird.xyz", text)
        self.assertIn("跳过", text)
        self.assertIn("XYZ", text)

    def test_csv_has_bom_and_quotes(self):
        path = cli.write_plan_report(
            self.tmp / "plan.csv",
            [(Path("a,b.png"), "webp")],
            [],
            "en")
        raw = path.read_bytes()
        self.assertTrue(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8-sig")
        self.assertIn("source,target,status,detail", text)
        self.assertIn('"a,b.png"', text)
        self.assertIn("plan", text)

    def test_json_rows(self):
        path = cli.write_plan_report(
            self.tmp / "plan.json",
            [(Path("a.png"), "webp")], [], "zh-CN")
        payload = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(payload["plan"][0]["source"], "a.png")
        self.assertEqual(payload["plan"][0]["status"], "计划")

    def test_creates_parent_dir(self):
        target = self.tmp / "nested" / "deep" / "plan.md"
        cli.write_plan_report(target, [], [], "zh-CN")
        self.assertTrue(target.is_file())


if __name__ == "__main__":
    unittest.main()
