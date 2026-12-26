"""pytest 统一入口：把脚本式测试作为子进程逐个跑，任一失败即整体失败。

为什么要包一层：这些套件会真实拉起 FFmpeg / LibreOffice / 7z 解压，
单跑一次各几十秒到几分钟，且各自维护自己的断言与清理逻辑，直接改写成
pytest 函数会打散它们的历史结构。这里只负责"统一调度 + 统一退出码"。
"""
from __future__ import annotations

import os
import subprocess
import sys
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


@pytest.mark.suite
@pytest.mark.parametrize("suite", SELECTED,
                         ids=[s.removesuffix(".py") for s in SELECTED])
def test_suite(suite: str) -> None:
    script = ROOT / "tests" / suite
    limit = TIMEOUTS.get(suite, DEFAULT_TIMEOUT)
    try:
        proc = subprocess.run(
            [str(PY), str(script)],
            cwd=ROOT,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=limit,
        )
    except subprocess.TimeoutExpired:
        # 超时要和「断言失败」分开说清楚：挂了和错了是两种病，
        # 以前统一 30 分钟超时，看不出是哪一类。
        pytest.fail(f"{suite} 超过 {limit}s 仍未结束，按挂起处理（子进程已被杀掉）")
    tail = "\n".join((proc.stdout or "").strip().splitlines()[-15:])
    if proc.returncode != 0:
        log_dir = ROOT / ".runtime" / "temp" / "suite_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"{suite}.log").write_text(
            (proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or ""),
            encoding="utf-8",
        )
    assert proc.returncode == 0, f"{suite} 失败（exit={proc.returncode}）\n{tail}\n{proc.stderr[-2000:]}"
