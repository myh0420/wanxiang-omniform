"""同名「跳过」档的队列行为（1.65.0）。

跳过是在队列动手前判定的：目标名已经有货，就不调转换器，直接把现成文件当结果，
状态仍是 done，挂一条 job.skipped 说明。这里钉四件事：

1. 命中时不调转换器，产物路径指向已有文件，note 是 job.skipped；
2. 没命中时照旧转换，note 为空；
3. 改名/覆盖两档完全不受影响；
4. 多源任务（合并、打包）永不跳过——输出名不代表任何一个源的 stem。
"""
from __future__ import annotations

import shutil
import sys
import tempfile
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


class FakeConverter:
    """按输出目录规则落一个真文件，并记调用次数（验证「跳过就没跑」）。"""

    def __init__(self, storage: OutputStorage) -> None:
        self.storage = storage
        self.calls = 0

    def target_category(self) -> str:
        return "document"

    def convert(self, job: Job) -> Result:
        self.calls += 1
        out = self.storage.plan_output(job.primary_source, "docx",
                                       category="document")
        out.write_bytes(b"new")
        return Result.success(out)


def run(storage, sources, target, preset=None):
    queue = JobQueue(None, EventBus(), None, storage=storage)
    job = Job(sources=list(sources), target_format=target, preset=preset or {})
    converter = FakeConverter(storage)
    result = queue._run("job-1", job, converter)
    return job, result, converter


def main() -> int:
    tmp = Path(tempfile.mkdtemp(prefix="omniform-skip-"))
    try:
        out = tmp / "out"
        src_dir = tmp / "src"
        src_dir.mkdir()
        pdf = src_dir / "报告.pdf"
        pdf.write_bytes(b"pdf")
        other = src_dir / "附件.pdf"
        other.write_bytes(b"pdf")
        target = Format("docx", "document", None)

        # 1. 跳过档 + 目标已存在：不调转换器，指向现成文件
        store = OutputStorage(out, conflict="skip")
        (out / "报告.docx").write_bytes(b"old")
        job, result, conv = run(store, [pdf], target)
        check("跳过时没调转换器", conv.calls == 0, conv.calls)
        check("跳过仍算成功", result.ok and job.status == "done", job.status)
        check("跳过指向已有文件", job.output == out / "报告.docx", job.output)
        check("跳过挂 note", job.note_code == "job.skipped", job.note_code)
        check("note 带上文件名",
              (job.note_params or {}).get("name") == "报告.docx", job.note_params)
        check("已有文件没被改写",
              (out / "报告.docx").read_bytes() == b"old")
        check("没有另造 -1 文件", not (out / "报告-1.docx").exists())

        # 2. 跳过档 + 目标空着：照旧转换，无 note
        job, result, conv = run(store, [other], target)
        check("未命中时正常转换", conv.calls == 1, conv.calls)
        check("未命中时产物是新文件", job.output == out / "附件.docx", job.output)
        check("未命中时没有 note", job.note_code is None, job.note_code)

        # 3. 改名档：同名照样转换，产出 -1
        rename = OutputStorage(out, conflict="rename")
        job, result, conv = run(rename, [pdf], target)
        check("改名档仍会转换", conv.calls == 1, conv.calls)
        check("改名档产出 -1", job.output == out / "报告-1.docx", job.output)
        check("改名档无跳过 note", job.note_code is None, job.note_code)

        # 4. 覆盖档：同名转换并覆盖
        before = (out / "报告.docx").read_bytes()
        overwrite = OutputStorage(out, conflict="overwrite")
        job, result, conv = run(overwrite, [pdf], target)
        check("覆盖档仍会转换", conv.calls == 1, conv.calls)
        check("覆盖档保留原名", job.output == out / "报告.docx", job.output)
        check("覆盖档确实换了内容",
              (out / "报告.docx").read_bytes() == b"new" and before == b"old")

        # 5. 多源任务永不跳过（合并/打包的输出名不代表某个源的 stem）
        skip_multi = OutputStorage(out, conflict="skip")
        job, result, conv = run(skip_multi, [pdf, other], target)
        check("多源任务不跳过", conv.calls == 1, conv.calls)
        check("多源任务无跳过 note", job.note_code is None, job.note_code)

        # 6. 没有 storage（CLI 一次性进程）时不预判，照旧转换
        queue = JobQueue(None, EventBus(), None)
        job = Job(sources=[pdf], target_format=target, preset={})
        conv = FakeConverter(OutputStorage(out, conflict="rename"))
        result = queue._run("job-9", job, conv)
        check("无 storage 时照旧转换", conv.calls == 1 and result.ok, conv.calls)

        print(f"\ntest_skip_conflict：{checks} 项通过")
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
