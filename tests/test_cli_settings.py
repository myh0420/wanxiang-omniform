"""命令行 settings 与 history --clear：与网页设置页对齐的两项。

设置写的是和界面同一份 data/config.json；历史清空与网页「历史」页那个
清空按钮共用 HistoryStore.clear()，避免两处口径不一。
"""
import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.config import ConfigStore  # noqa: E402
from infrastructure.job_history import HistoryStore  # noqa: E402
from interfaces import cli  # noqa: E402


class FakeQueue:
    def __init__(self, limit=4):
        self.limit = limit

    def files_workers(self):
        return self.limit

    def set_files_workers(self, value):
        self.limit = max(1, min(16, int(value)))
        return self.limit


class FakeStorage:
    def __init__(self, root):
        self.default_dir = Path(root)
        self.rules = {}

    def set_default_dir(self, path):
        path = Path(path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        self.default_dir = path
        return path

    def set_rules(self, subdirs=None, conflict=None):
        if subdirs:
            self.rules["subdirs"] = subdirs
        if conflict:
            self.rules["conflict"] = conflict


class SettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="omniform-settings-"))
        self.cfg_path = self.tmp / "config.json"
        self.cfg = ConfigStore(self.cfg_path)
        self.svc = SimpleNamespace(
            storage=FakeStorage(self.tmp / "out"),
            queue=FakeQueue(),
            history_store=HistoryStore(self.tmp / "h.jsonl"),
        )

    def test_value_defaults(self):
        self.assertEqual(cli._setting_value(self.cfg, self.svc, "conflict"), "rename")
        self.assertEqual(cli._setting_value(self.cfg, self.svc, "output_subdirs"), "none")
        self.assertEqual(cli._setting_value(self.cfg, self.svc, "history_limit"), "500")
        self.assertEqual(cli._setting_value(self.cfg, self.svc, "verify_output"), "true")
        self.assertIn("（默认）",
                      cli._setting_value(self.cfg, self.svc, "output_dir"))

    def test_set_conflict_applies_rules(self):
        ok, value = cli._apply_setting(self.cfg, self.svc, "conflict", "overwrite")
        self.assertTrue(ok)
        self.assertEqual(value, "overwrite")
        self.assertEqual(self.svc.storage.rules.get("conflict"), "overwrite")
        self.assertEqual(self.cfg.get("conflict"), "overwrite")

    def test_bad_conflict_rejected(self):
        ok, value = cli._apply_setting(self.cfg, self.svc, "conflict", "覆盖")
        self.assertFalse(ok)
        self.assertIsNone(self.cfg.get("conflict"))

    def test_history_limit_range(self):
        ok, _ = cli._apply_setting(self.cfg, self.svc, "history_limit", "10")
        self.assertFalse(ok)
        ok, value = cli._apply_setting(self.cfg, self.svc, "history_limit", "80")
        self.assertTrue(ok)
        self.assertEqual(value, "80")
        self.assertEqual(self.svc.history_store.limit, 80)

    def test_output_dir_is_absolute(self):
        ok, value = cli._apply_setting(self.cfg, self.svc, "output_dir", "rel/sub")
        self.assertTrue(ok)
        self.assertTrue(Path(value).is_absolute())
        self.assertEqual(self.cfg.get("output_dir"), value)

    def test_files_workers_clamped(self):
        # 与网页设置页一致：超范围由队列钳到 1–16，回显的是落定值，
        # 用户看到「已保存 files_workers = 16」就知道被改小了
        ok, value = cli._apply_setting(self.cfg, self.svc, "files_workers", "99")
        self.assertTrue(ok)
        self.assertEqual(value, "16")
        self.assertEqual(self.cfg.get("files_workers"), 16)
        ok, value = cli._apply_setting(self.cfg, self.svc, "files_workers", "3")
        self.assertTrue(ok)
        self.assertEqual(value, "3")

    def test_verify_output_accepts_chinese_no(self):
        ok, value = cli._apply_setting(self.cfg, self.svc, "verify_output", "否")
        self.assertTrue(ok)
        self.assertEqual(value, "false")
        self.assertEqual(self.cfg.get("verify_output"), False)

    def test_language_set_and_reject(self):
        ok, value = cli._apply_setting(self.cfg, self.svc, "language", "en")
        self.assertTrue(ok)
        self.assertEqual(value, "en")
        ok, _ = cli._apply_setting(self.cfg, self.svc, "language", "klingon")
        self.assertFalse(ok)

    def test_unknown_key_exits_2(self):
        args = SimpleNamespace(action="set", key="nope", value="1",
                               json=False, language="zh-CN")
        original = cli._service_from_args, cli._preset_config
        cli._service_from_args = lambda _a: self.svc
        cli._preset_config = lambda: self.cfg
        buf = io.StringIO()
        try:
            with redirect_stdout(buf), self.assertRaises(SystemExit) as ctx:
                cli.cmd_settings(args)
        finally:
            cli._service_from_args, cli._preset_config = original
        self.assertEqual(ctx.exception.code, 2)
        self.assertIn("不认识的设置项", buf.getvalue())


class HistoryClearTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="omniform-clear-"))
        self.store = HistoryStore(self.tmp / "h.jsonl")
        self.store.record({"job_id": "job-1", "status": "done"})
        self.store.record({"job_id": "job-2", "status": "failed"})
        self.svc = SimpleNamespace(history_store=self.store)

    def run_clear(self, as_json=False):
        args = SimpleNamespace(action=None, limit=20, failed=False, today=False,
                               json=as_json, language="zh-CN", clear=True)
        original = cli._service_from_args
        cli._service_from_args = lambda _a: self.svc
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                cli.cmd_history(args)
        finally:
            cli._service_from_args = original
        return buf.getvalue()

    def test_clear_reports_count(self):
        out = self.run_clear()
        self.assertIn("已清空 2 条", out)
        self.assertEqual(self.store.load(), [])

    def test_clear_twice_is_zero(self):
        self.run_clear()
        out = self.run_clear()
        self.assertIn("已清空 0 条", out)

    def test_clear_json(self):
        payload = json.loads(self.run_clear(as_json=True))
        self.assertEqual(payload["cleared"], 2)


if __name__ == "__main__":
    unittest.main()
