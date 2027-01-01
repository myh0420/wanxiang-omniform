"""pytest 统一入口：把脚本式测试作为子进程逐个跑，任一失败即整体失败。

为什么要包一层：这些套件会真实拉起 FFmpeg / LibreOffice / 7z 解压，
单跑一次各几十秒到几分钟，且各自维护自己的断言与清理逻辑，直接改写成
pytest 函数会打散它们的历史结构。这里只负责"统一调度 + 统一退出码"。

两个坑（1.66.3 之后的排查结论）：

1. 以前用 `subprocess.run(capture_output=True, timeout=...)`：输出全收进内存，
   超时只杀直接子进程，随后仍要读干净管道——套件拉起的 FFmpeg / soffice / Edge
   孙进程攥着同一根 stdout 句柄时，读永远等不到 EOF，600/720/900 秒的硬超时
   形同虚设。现在输出直接写文件、超时走 `taskkill /F /T` 连孙进程一起杀。
2. 以前只在最后汇总，全量档 40 多个套件要跑四五十分钟，中间一行输出都没有，
   看起来就是"挂着不动"。现在每项开始/结束各打一行，并同步写
   `.runtime/temp/suite_progress.log`，另开一个窗口 `Get-Content -Wait` 就能看进度。
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PY = ROOT / ".venv" / "Scripts" / "python.exe"
if not PY.exists():                       # 非 Windows 或未建 venv 时退回当前解释器
    PY = Path(sys.executable)

SUITES = [
    "test_e2e.py",
    "test_media.py",
    "test_dsd_ape.py",
    "test_video_frame.py",
    "test_subtitle_burn.py",
    "test_data.py",
    "test_data_formats.py",
    "test_table_style.py",
    "test_xlsx_merge.py",
    "test_dbf.py",
    "test_sqlite.py",
    "test_avro.py",
    "test_columnar.py",
    "test_document_pdf.py",
    "test_docx_toc.py",
    "test_pdf_docx_fidelity.py",
    "test_pdf_edit.py",
    "test_pdf_exports.py",
    "test_epub_input.py",
    "test_psd_layers.py",
    "test_archive7z.py",
    "test_archive_volumes.py",
    "test_archive_encrypt.py",
    "test_subtitle.py",
    "test_text.py",
    "test_image_formats.py",
    "test_jxl.py",
    "test_hdr.py",
    "test_structured.py",
    "test_workbook_sheets.py",
    "test_font.py",
    "test_release_tools.py",
    "test_job_note.py",
    "test_ui_locale.py",
    "test_pdf_run_size.py",
    "test_archive_modern.py",
    "test_office_archive.py",
    "test_archive_split.py",
    "test_mail_ics_pdf_forms.py",
    "test_slides.py",
    "test_svg.py",
    "test_rar_password.py",
    "test_web_async.py",
    "test_i18n.py",
    "test_capabilities_doc.py",
    "test_release_workflow.py",
    "test_fetch_tools.py",

    # ↓↓↓ 2026-12 收编：27 个模块级脚本（自建 check() 顶层跑，pytest 收不到它们，
    #     既不在 python_files 也不在这里，等于从来没人跑）。逐个 `python tests/<文件>`
    #     确认全绿后接进调度；耗时是单跑实测值，合计约 11 分钟。
    "test_batch_report.py",         # 2.5s 36 项：批量转换报告
    "test_concurrency.py",          # 42s 并发独占与排队
    "test_export_text.py",          # 175s 55 项：整份导出 txt（大样张，慢）
    "test_lan_access.py",           # 5.5s 30 项：局域网口令与文件
    "test_maintenance.py",          # 0.3s 14 项：缓存清理
    "test_output_rules.py",         # 0.6s 27 项：产物命名与冲突
    "test_pdf_archive.py",          # 8.6s 38 项：可访问性 PDF
    "test_pdf_outline.py",          # 5.1s 33 项：书签与目录
    "test_pdf_pair.py",             # 6.1s 37 项：双页/折页
    "test_pdf_publish.py",          # 4.5s 41 项：印刷出血与裁切
    "test_pdf_tools.py",            # 3.8s 42 项：合并/拆分/加密
    "test_preset_pin.py",           # 2.7s 快捷预设钉住
    "test_preview.py",              # 6.9s 44 项：预览骨架
    "test_preview_docx.py",         # 43s 24 项：docx 预览
    "test_preview_pages.py",        # 4.6s 20 项：分页
    "test_preview_png.py",          # 4.3s PNG 预览
    "test_preview_search.py",       # 17.7s 50 项：选字与搜索
    "test_preview_sheet.py",        # 256s 51 项：表格预览（最慢的一项，别当它挂了）
    "test_queue_cancel.py",         # 1.6s 12 项：取消队列
    "test_restore.py",              # 10s 16 项：恢复上次状态
    "test_skip_conflict.py",        # 0.9s 19 项：同名跳过档
    "test_target_groups.py",        # 4.8s 24 项：目标分组
    "test_tray.py",                 # 2.1s 27 项：托盘与通知
    "test_upload_abort.py",         # 6.9s 13 项：上传中断
    "test_verify.py",               # 2.0s 16 项：产物抽检
    "test_watch.py",                # 8.1s 监视目录
    "test_watch_preset.py",         # 9.4s 28 项：监视 + 预设
]


# 提交前要跑的那一档：本批改动的直接相关面 + 全部纯函数用例。
# 全量在 4 核机器上串行 15 分钟左右，改一行就等这么久没人愿意跑，
# 分档之后「改完先跑快档、发版前跑全量」才落得下去。
# 实测（本机 4 核）：12 个套件、用例时间约 140 秒，整轮约 4 分钟。
# 取舍：每个套件都是独立子进程，光 python 起停就要 6 秒上下，塞满就必然超 5 分钟；
# 所以只留「本批改动面 + 基础设施」——表格/字体/备注/i18n/发版脚本/结构化文本，
# 压缩、图片、Office、音视频这些重的留给全量档。
FAST_SUITES = {
    "test_font.py",                 # 6.6s 字体子集/转换
    "test_workbook_sheets.py",      # 48.9s xls 分表与整簿
    "test_data.py",                 # 15.1s 表格读写
    "test_structured.py",           # 9.9s 结构化文本
    "test_subtitle.py",             # 16.1s 字幕互转
    "test_i18n.py",                 # 30.5s 词条与语言包
    "test_capabilities_doc.py",     # 8.8s 能力矩阵文档
    "test_release_tools.py",        # 0.5s 发版脚本
    "test_release_workflow.py",     # 2.2s 工作流 YAML
    "test_fetch_tools.py",          # 1.1s 产物核对
    "test_job_note.py",             # 本批新增：备注与高级参数
    "test_ui_locale.py",            # 1.57.1 新增：界面语言包覆盖与一致性
    # 收编的模块级脚本里最便宜的几个，快档顺手带上（合计约 13s）
    "test_maintenance.py",
    "test_output_rules.py",
    "test_skip_conflict.py",
    "test_queue_cancel.py",
    "test_verify.py",
    "test_tray.py",
    "test_batch_report.py",
    "test_preset_pin.py",
    "test_pdf_run_size.py",         # 1.58.0 新增：PDF→docx 段内字号归一
    "test_rar_password.py",         # 16.4s 加密压缩包（曾经会挂，靠超时兜）
}

# 每个套件的硬超时（秒）。默认 10 分钟：正常套件 1 分钟内就结束，
# 真挂住时不该让整轮回归停在 30 分钟上。
DEFAULT_TIMEOUT = 600
TIMEOUTS = {
    "test_web_async.py": 720,       # 单跑约 150s，机器忙时更久
    "test_e2e.py": 900,
    "test_media.py": 900,
    "test_office_archive.py": 900,
    "test_document_pdf.py": 900,
    "test_epub_input.py": 900,
    "test_rar_password.py": 240,    # 这么小的样本 4 分钟还没完就是挂了
}

# OMNIFORM_SUITE_SET=fast 只跑快档；默认全量
SELECTED = ([s for s in SUITES if s in FAST_SUITES]
            if os.environ.get("OMNIFORM_SUITE_SET", "").lower() == "fast"
            else SUITES)

PROGRESS_LOG = ROOT / ".runtime" / "temp" / "suite_progress.log"


def _note(line: str) -> None:
    """进度同时进日志和 stdout：pytest 带 `-s` 时终端直接可见。

    并行跑（`-n 4`）时加上 `[gwN]` 前缀，否则几个 worker 的行混在一起看不出谁是谁。
    """
    worker = os.environ.get("PYTEST_XDIST_WORKER", "").strip()
    if worker:
        line = f"[{worker}] {line}"
    PROGRESS_LOG.parent.mkdir(parents=True, exist_ok=True)
    with PROGRESS_LOG.open("a", encoding="utf-8") as fh:
        fh.write(line + "\n")
    print(line, flush=True)


def _kill_tree(pid: int) -> None:
    """连孙进程一起杀。

    套件会起 FFmpeg / soffice / Edge；只 kill 直接子进程的话，孙进程继续跑，
    文件句柄不释放，下一轮套件还会撞上它们留下的锁与半成品。
    """
    if sys.platform.startswith("win"):
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(pid)],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=False)
        return
    try:
        os.killpg(pid, 9)
    except OSError:
        pass


@pytest.mark.suite
@pytest.mark.parametrize("suite", SELECTED,
                         ids=[s.removesuffix(".py") for s in SELECTED])
def test_suite(suite: str) -> None:
    script = ROOT / "tests" / suite
    limit = TIMEOUTS.get(suite, DEFAULT_TIMEOUT)
    log_dir = ROOT / ".runtime" / "temp" / "suite_logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f"{suite}.log"

    env = dict(os.environ)
    # 与 tests/_suite_paths.py 同一个目录：产物关在仓库里，不碰用户的真实产物目录。
    # 并行跑（-n）时按 worker 分开，套件之间的同名样张才不会互相删掉。
    worker = env.get("PYTEST_XDIST_WORKER", "").strip() or "local"
    env["OMNIFORM_OUTPUT"] = str(
        ROOT / ".runtime" / "temp" / "suite_out" / worker)
    env["PYTHONIOENCODING"] = "utf-8"
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)

    _note(f"[开始] {suite}（上限 {limit}s）")
    started = time.monotonic()
    # 输出写文件而不是抓进内存：管道读不到 EOF 会把超时变成无限等待
    with log_path.open("w", encoding="utf-8", errors="replace") as fh:
        proc = subprocess.Popen(
            [str(PY), str(script)],
            cwd=ROOT,
            stdin=subprocess.DEVNULL,
            stdout=fh,
            stderr=subprocess.STDOUT,
            env=env,
            creationflags=flags,
        )
        try:
            code = proc.wait(timeout=limit)
        except subprocess.TimeoutExpired:
            _kill_tree(proc.pid)
            proc.wait(timeout=30)
            elapsed = time.monotonic() - started
            _note(f"[挂起] {suite} 超过 {limit}s 被强制结束（{elapsed:.0f}s）")
            # 超时要和「断言失败」分开说清楚：挂了和错了是两种病，
            # 以前统一 30 分钟超时，看不出是哪一类。
            pytest.fail(
                f"{suite} 超过 {limit}s 仍未结束，按挂起处理（进程树已杀掉，"
                f"日志 {log_path}）")
    elapsed = time.monotonic() - started
    text = log_path.read_text(encoding="utf-8", errors="replace")
    tail = "\n".join(text.strip().splitlines()[-15:])
    _note(f"[结束] {suite} {elapsed:.1f}s exit={code}")
    assert code == 0, f"{suite} 失败（exit={code}, {elapsed:.0f}s）\n{tail}\n日志：{log_path}"
