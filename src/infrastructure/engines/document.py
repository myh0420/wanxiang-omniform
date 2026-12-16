"""文档引擎适配器：PDF ↔ Word。

PDF→docx 用 pdf2docx（基于 PyMuPDF，纯 Python）。
docx→pdf 用 LibreOffice 无头模式（工程内置 tools/libreoffice 便携版，
或系统已安装的 LibreOffice / SOFFICE_PATH 环境变量）。

统一成 Engine 协议的 run(job, preset, output)。
"""
from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import tempfile
import threading
import time
import zipfile
from pathlib import Path

from domain.model import Job, Result

# 进程内串行 + 跨进程（Web 服务/CLI/tests）串行：共享同一个 LibreOffice 用户配置目录，
# 避免多实例同时启动时互相抢配置锁导致"无产物"或卡死
_SOFFICE_LOCK = threading.Lock()
_SOFFICE_LOCK_TIMEOUT = 240.0


def _lock_file(fh, timeout: float) -> None:
    deadline = time.monotonic() + timeout
    if os.name == "nt":
        import msvcrt
        while True:
            try:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                return
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("等待 LibreOffice 空闲超时")
                time.sleep(0.2)
    else:
        import fcntl
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)


def _unlock_file(fh) -> None:
    try:
        if os.name == "nt":
            import msvcrt
            fh.seek(0)
            msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


@contextlib.contextmanager
def _soffice_run_lock(root: Path):
    """跨进程互斥锁：锁文件放在工程 .runtime/soffice.lock。"""
    lock_path = root / ".runtime" / "soffice.lock"
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    with _SOFFICE_LOCK:
        with open(lock_path, "a+b") as fh:
            fh.seek(0, os.SEEK_END)
            if fh.tell() == 0:
                fh.write(b"\0")
                fh.flush()
            _lock_file(fh, _SOFFICE_LOCK_TIMEOUT)
            try:
                yield
            finally:
                _unlock_file(fh)


def _find_soffice() -> Path | None:
    """按优先级定位 LibreOffice 可执行文件。

    顺序：SOFFICE_PATH 环境变量 → 工程 tools/libreoffice/ → 系统 PATH
    （macOS 额外检查 /Applications/LibreOffice.app）。
    """
    names = ("soffice.exe", "soffice.com") if os.name == "nt" else ("soffice", "libreoffice")
    candidates: list[Path] = []

    env_path = os.environ.get("SOFFICE_PATH")
    if env_path:
        p = Path(env_path)
        if p.is_dir():
            candidates.extend(p / n for n in names)
        else:
            candidates.append(p)

    from paths import BASE_ROOT

    root = BASE_ROOT
    lo_dir = root / "tools" / "libreoffice"
    if os.name == "nt":
        candidates.append(lo_dir / "program" / "soffice.exe")
        candidates.append(lo_dir / "program" / "soffice.com")
        candidates.append(lo_dir / "soffice.exe")
    else:
        candidates.append(lo_dir / "program" / "soffice")
        candidates.append(lo_dir / "soffice")
        candidates.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))

    for name in ("soffice", "libreoffice", "soffice.exe", "soffice.com"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    return next((c for c in candidates if c.is_file()), None)


def _is_real_docx(src: Path) -> bool:
    """确认源文件是有效 docx（OOXML 包内含 word/document.xml）。"""
    try:
        with zipfile.ZipFile(src) as zf:
            return "word/document.xml" in zf.namelist()
    except (zipfile.BadZipFile, OSError):
        return False


def _clean_detail(text: str, limit: int = 200) -> str:
    """把 LibreOffice 输出压缩成一句可读的错误说明。"""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    joined = " / ".join(lines[-2:]) if lines else ""
    return joined[:limit] if joined else "未生成 PDF 文件"


class DocumentEngine:
    """文档引擎：领域层不知道背后是 pdf2docx 还是 LibreOffice。"""

    def available(self) -> bool:
        try:
            import pdf2docx  # noqa: F401
            return True
        except ImportError:
            pass
        return _find_soffice() is not None

    def run(self, job: Job, preset: dict, output) -> Result:
        src = job.primary_source
        target_ext = job.target_format.ext.lower()
        try:
            # 目标格式与源格式一一对应（探测已在模板方法里做完），按目标分派即可
            if target_ext == "docx":
                return self._pdf_to_docx(Path(src), Path(output))
            if target_ext == "pdf":
                return self._docx_to_pdf(job, Path(src), Path(output))
            return Result.failure(
                f"文档转换 {src.suffix.lstrip('.') or '未知'} → {target_ext} 暂未实现"
            )
        except Exception as exc:
            return Result.failure(f"文档转换出错：{exc}")

    def _pdf_to_docx(self, src: Path, output: Path) -> Result:
        try:
            from pdf2docx import Converter as Pdf2Docx
        except ImportError:
            return Result.failure(
                "缺少 PDF→Word 支持库 pdf2docx，请先运行 安装依赖.bat / install.sh 安装依赖。"
            )
        cv = Pdf2Docx(str(src))
        try:
            cv.convert(str(output))
        finally:
            cv.close()
        return Result.success(output)

    def _docx_to_pdf(self, job: Job, src: Path, output: Path) -> Result:
        # 先确认确实是 Word 文档：损坏文件/任意文本即使被 LibreOffice 当纯文本“成功”导出，
        # 也不是用户要的 docx → pdf，这里提前拦下
        if not _is_real_docx(src):
            return Result.failure(
                "源文件不是有效的 docx 文档（缺少 Word 正文结构），无法转换为 PDF。"
            )

        exe = _find_soffice()
        if exe is None:
            return Result.failure(
                "未找到 LibreOffice（docx → pdf 需要它）：请安装 LibreOffice，"
                "或将便携版放到工程 tools/libreoffice/，或设置 SOFFICE_PATH 环境变量。"
            )

        from paths import BASE_ROOT

        root = BASE_ROOT
        tmp_root = root / ".runtime" / "temp"
        tmp_root.mkdir(parents=True, exist_ok=True)
        workdir = Path(tempfile.mkdtemp(prefix="omniform_lo_", dir=str(tmp_root)))
        profile = root / ".runtime" / "lo_profile"
        profile.mkdir(parents=True, exist_ok=True)

        # 子进程的临时目录也指向工程内；用户配置隔离到工程 .runtime，不写系统用户目录
        env = os.environ.copy()
        env["TEMP"] = env["TMP"] = env["TMPDIR"] = str(workdir)
        cmd = [
            str(exe),
            "--headless", "--norestore", "--nolockcheck", "--nodefault",
            "--nofirststartwizard",
            f"-env:UserInstallation={profile.as_uri()}",
            "--convert-to", "pdf",
            "--outdir", str(workdir),
            str(src),
        ]
        creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)

        try:
            job.progress = 0.15
            with _soffice_run_lock(root):
                proc = subprocess.run(
                    cmd, capture_output=True, text=True, encoding="utf-8",
                    errors="replace", timeout=180, env=env,
                    creationflags=creationflags,
                )
            job.progress = 0.85

            produced = next((p for p in workdir.glob("*.pdf") if p.is_file()), None)
            if produced is None or produced.stat().st_size == 0:
                detail = _clean_detail(proc.stderr or proc.stdout)
                return Result.failure(f"docx → pdf 转换失败：{detail}")

            output.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(produced), str(output))
            return Result.success(output)
        except TimeoutError:
            return Result.failure("LibreOffice 正被其他任务占用，等待超时，请稍后重试。")
        except subprocess.TimeoutExpired:
            return Result.failure(
                "LibreOffice 转换超时（docx → pdf 超过 180 秒），请检查文档是否过大或损坏。"
            )
        except OSError as exc:
            return Result.failure(f"无法启动 LibreOffice：{exc}")
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
