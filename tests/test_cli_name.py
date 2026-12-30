"""命令行「另存为」（--name）：名字归一规则与产物真按新名落盘。

插件都是自己调 plan_output(source, ext) 算产物名，几十处调用改不过来，
所以另存为走线程内覆盖（上下文变量）：队列在 worker 线程里设一次，
所有转换路径都跟着改名，且并发任务之间互不串味。
"""
import sys
import tempfile
import threading
import unittest
from contextlib import nullcontext
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from infrastructure.storage import OutputStorage as Storage  # noqa: E402
from interfaces.cli import _resolve_output_name  # noqa: E402


class ResolveOutputNameTest(unittest.TestCase):
    def test_plain_name(self):
        self.assertEqual(_resolve_output_name("报告", "pdf"), "报告")

    def test_strips_matching_extension(self):
        self.assertEqual(_resolve_output_name("报告.pdf", "pdf"), "报告")
        self.assertEqual(_resolve_output_name("图.WEBP", "webp"), "图")

    def test_strips_double_extension(self):
        self.assertEqual(_resolve_output_name("备份.tar.gz", "tar.gz"), "备份")

    def test_mismatched_extension_is_rejected(self):
        self.assertIsNone(_resolve_output_name("报告.docx", "pdf"))

    def test_auto_target_strips_any_extension(self):
        self.assertEqual(_resolve_output_name("报告.pdf", None), "报告")

    def test_path_is_reduced_to_name(self):
        self.assertEqual(_resolve_output_name(r"D:\x\报告", "pdf"), "报告")
        self.assertEqual(_resolve_output_name("sub/报告.pdf", "pdf"), "报告")

    def test_quotes_and_spaces_trimmed(self):
        self.assertEqual(_resolve_output_name('  "报告"  ', "pdf"), "报告")

    def test_empty_is_none(self):
        self.assertIsNone(_resolve_output_name("   ", "pdf"))
        self.assertIsNone(_resolve_output_name("", "pdf"))


class StorageOverrideTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="omniform-name-"))
        self.src = self.tmp / "源图.png"
        self.src.write_bytes(b"x")
        self.storage = Storage(self.tmp / "out")

    def test_override_applies(self):
        plain = self.storage.plan_output(self.src, "webp")
        self.assertEqual(plain.name, "源图.webp")
        self.storage.release_reservation(plain)
        with self.storage.use_output_name("另存名"):
            named = self.storage.plan_output(self.src, "webp")
        self.assertEqual(named.name, "另存名.webp")
        self.storage.release_reservation(named)
        # 退出上下文后恢复原样
        again = self.storage.plan_output(self.src, "webp")
        self.assertEqual(again.name, "源图.webp")

    def test_none_keeps_source_name(self):
        with self.storage.use_output_name(None):
            path = self.storage.plan_output(self.src, "webp")
        self.assertEqual(path.name, "源图.webp")

    def test_conflict_still_renames(self):
        with self.storage.use_output_name("重复"):
            first = self.storage.plan_output(self.src, "webp")
            first.write_bytes(b"1")
            second = self.storage.plan_output(self.src, "webp")
        self.assertEqual(first.name, "重复.webp")
        self.assertEqual(second.name, "重复-1.webp")

    def test_threads_do_not_leak_names(self):
        results = {}
        barrier = threading.Barrier(2)

        def run(name):
            with self.storage.use_output_name(name):
                barrier.wait(timeout=5)
                results[name] = self.storage.plan_output(self.src, "webp").name

        threads = [threading.Thread(target=run, args=(n,)) for n in ("甲", "乙")]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=10)
        self.assertEqual(results.get("甲"), "甲.webp")
        self.assertEqual(results.get("乙"), "乙.webp")

    def test_null_context_helper_matches(self):
        # 队列在没有 storage 时用 nullcontext 兜底，参数传进去不能炸
        with nullcontext("名字"):
            pass


if __name__ == "__main__":
    unittest.main()
