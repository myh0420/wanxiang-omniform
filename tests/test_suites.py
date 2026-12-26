"""pytest 统一入口：把脚本式测试作为子进程逐个跑，任一失败即整体失败。

为什么要包一层：这些套件会真实拉起 FFmpeg / LibreOffice / 7z 解压，
单跑一次各几十秒到几分钟，且各自维护自己的断言与清理逻辑，直接改写成
pytest 函数会打散它们的历史结构。这里只负责"统一调度 + 统一退出码"。
"""
from __future__ import annotations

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


@pytest.mark.suite
@pytest.mark.parametrize("suite", SUITES, ids=[s.removesuffix(".py") for s in SUITES])
def test_suite(suite: str) -> None:
    script = ROOT / "tests" / suite
    proc = subprocess.run(
        [str(PY), str(script)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=1800,
    )
    tail = "\n".join((proc.stdout or "").strip().splitlines()[-15:])
    if proc.returncode != 0:
        log_dir = ROOT / ".runtime" / "temp" / "suite_logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        (log_dir / f"{suite}.log").write_text(
            (proc.stdout or "") + "\n--- stderr ---\n" + (proc.stderr or ""),
            encoding="utf-8",
        )
    assert proc.returncode == 0, f"{suite} 失败（exit={proc.returncode}）\n{tail}\n{proc.stderr[-2000:]}"
