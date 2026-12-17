"""可选引擎管理：按需下载并安装 LibreOffice。

打包版不再内置 1.6GB 的 LibreOffice，只在用户第一次使用 docx → PDF 时
提示安装。安装包固定为官方 MSI，下载后校验 SHA-256，再用 Windows 的
administrative install 解包到 tools/libreoffice/，不需要管理员权限。

设计边界：
- 只支持 Windows x86-64 的自动安装；其它平台提示用系统包管理器。
- 不执行用户提供的任意 URL/MSI，下载地址和校验值写在代码里。
- 失败不覆盖已有可用引擎；半成品放 tools/.libreoffice-staging-*，结束清理。
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from paths import BASE_ROOT


@dataclass(frozen=True)
class EngineSpec:
    key: str
    name: str
    version: str
    url: str
    sha256: str
    filename: str
    download_mb: int


LIBREOFFICE = EngineSpec(
    key="libreoffice",
    name="LibreOffice",
    version="26.8.3",
    url=("https://download.documentfoundation.org/libreoffice/stable/26.8.3/"
         "win/x86_64/LibreOffice_26.8.3_Win_x86-64.msi"),
    sha256="0e6918c273eabbdbbd800ee0dacbbf130a14c13c2e4cec861b06dd59e015bf94",
    filename="LibreOffice_26.8.3_Win_x86-64.msi",
    download_mb=359,
)

_ACTIVE = {"downloading", "verifying", "extracting"}


def find_soffice(root: Path | None = None) -> Path | None:
    """按优先级定位 LibreOffice 可执行文件。

    顺序：SOFFICE_PATH 环境变量 → 可写根/包内 tools/libreoffice/ → 系统 PATH
    （macOS 额外检查 /Applications/LibreOffice.app）。

    Windows 上优先 ``soffice.com``：它是控制台启动器，会等 ``soffice.bin``
    真正转换完再退出；``soffice.exe`` 只负责拉起后台进程就立即返回，Python
    的 ``subprocess.run`` 会误以为转换结束，随后在输出目录里找不到 PDF。
    """
    from paths import tool_roots

    bases = [Path(root)] if root is not None else tool_roots()
    names = ("soffice.com", "soffice.exe") if os.name == "nt" else ("soffice", "libreoffice")
    candidates: list[Path] = []

    env_path = os.environ.get("SOFFICE_PATH")
    if env_path:
        p = Path(env_path)
        if p.is_dir():
            candidates.extend(p / n for n in names)
        else:
            candidates.append(p)

    for base in bases:
        lo_dir = base / "tools" / "libreoffice"
        if os.name == "nt":
            candidates.append(lo_dir / "program" / "soffice.com")
            candidates.append(lo_dir / "program" / "soffice.exe")
            candidates.append(lo_dir / "soffice.com")
            candidates.append(lo_dir / "soffice.exe")
        else:
            candidates.append(lo_dir / "program" / "soffice")
            candidates.append(lo_dir / "soffice")
    if sys.platform == "darwin":
        candidates.append(Path("/Applications/LibreOffice.app/Contents/MacOS/soffice"))

    for name in ("soffice.com", "soffice.exe", "soffice", "libreoffice"):
        found = shutil.which(name)
        if found:
            candidates.append(Path(found))

    return next((c for c in candidates if c.is_file()), None)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            chunk = fh.read(1 << 20)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest().lower()


def admin_extract_msi(msi: Path, target: Path, timeout: int = 900) -> Path:
    """用 msiexec /a 解包 MSI，返回找到的 LibreOffice 根目录。"""
    if os.name != "nt":
        raise RuntimeError("自动安装只支持 Windows")
    target.mkdir(parents=True, exist_ok=True)
    exe = Path(os.environ.get("SystemRoot", r"C:\Windows")) / "System32" / "msiexec.exe"
    if not exe.is_file():
        raise RuntimeError("找不到 msiexec.exe，无法解包安装包")
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    proc = subprocess.run(
        [str(exe), "/a", str(msi), "/qn", f"TARGETDIR={target}"],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=timeout, creationflags=creationflags,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip().splitlines()
        raise RuntimeError(f"msiexec 返回 {proc.returncode}：{detail[-1] if detail else '无输出'}")
    found = next((p for p in target.rglob("soffice.exe") if p.is_file()), None)
    if found is None:
        raise RuntimeError("安装包解包后没有找到 soffice.exe")
    return found.parent.parent if found.parent.name.lower() == "program" else found.parent


class EngineManager:
    """单引擎安装管理器；Web 进程内共用一个实例。"""

    def __init__(self, root: Path | None = None, spec: EngineSpec = LIBREOFFICE) -> None:
        self.root = Path(root) if root is not None else BASE_ROOT
        self.spec = spec
        self._lock = threading.Lock()
        self._state = "idle"
        self._progress = 0
        self._message = ""
        self._started_at = 0.0

    def _installable(self) -> bool:
        return (sys.platform == "win32"
                and platform.machine().lower() in ("amd64", "x86_64"))

    def _set(self, state: str, progress: int, message: str) -> None:
        with self._lock:
            self._state = state
            self._progress = max(0, min(100, int(progress)))
            self._message = message

    def _snapshot(self) -> tuple[str, int, str]:
        with self._lock:
            return self._state, self._progress, self._message

    def status(self) -> dict:
        exe = find_soffice(self.root)
        state, progress, message = self._snapshot()
        ready = exe is not None
        if ready and state not in ("downloading", "verifying", "extracting"):
            progress = 100
            if state != "done":
                state = "idle"
                message = "已就位"
            elif not message:
                message = "已就位"
        elif not ready and state == "idle":
            message = ("未安装，可下载官方安装包" if self._installable()
                       else "请用系统包管理器安装 LibreOffice")
        if not ready and state == "done":
            state, message = "failed", "安装结束但未找到 soffice.exe，请重试"
        return {
            "id": self.spec.key,
            "name": self.spec.name,
            "path": str(exe) if exe else "",
            "ready": ready,
            "source": "external" if exe and self.root / "tools" / "libreoffice" not in exe.parents
            else ("bundled" if exe else "missing"),
            "version": self.spec.version,
            "installable": self._installable(),
            "download_mb": self.spec.download_mb,
            "state": state if not ready else ("done" if state == "done" else "idle"),
            "progress": progress,
            "message": message,
        }

    def start_install(self) -> dict:
        """启动后台安装；已有安装或正在安装时直接返回当前状态。"""
        if find_soffice(self.root) is not None:
            return self.status()
        if not self._installable():
            self._set("failed", 0, "自动安装仅支持 Windows x86-64，请用系统包管理器安装 LibreOffice")
            return self.status()
        with self._lock:
            active = self._state in _ACTIVE
            if not active:
                self._state = "downloading"
                self._progress = 0
                self._message = "准备下载官方安装包"
                self._started_at = time.time()
        if active:
            return self.status()
        threading.Thread(target=self._worker, name="lo-installer", daemon=True).start()
        return self.status()

    def _worker(self) -> None:
        downloads = self.root / "data" / "downloads" / "libreoffice"
        staging = self.root / "tools" / f".libreoffice-staging-{uuid.uuid4().hex[:8]}"
        msi = downloads / self.spec.filename
        part = downloads / f"{self.spec.filename}.part"
        verified = False
        try:
            downloads.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.root).free
            if free < 2_600_000_000:
                raise RuntimeError("磁盘剩余空间不足 2.6GB，无法下载并解压 LibreOffice")
            if msi.is_file() and sha256_file(msi) == self.spec.sha256:
                verified = True
                self._set("verifying", 72, "安装包已存在，校验通过")
            else:
                self._download(msi, part)
                self._set("verifying", 72, "正在校验安装包")
                if sha256_file(msi) != self.spec.sha256:
                    msi.unlink(missing_ok=True)
                    raise RuntimeError("安装包 SHA-256 校验失败，已删除，请重试")
                verified = True
            self._set("extracting", 80, "正在解压安装包")
            lo_root = admin_extract_msi(msi, staging)
            target = self.root / "tools" / "libreoffice"
            backup = None
            if target.exists():
                backup = self.root / "tools" / f".libreoffice-old-{uuid.uuid4().hex[:8]}"
                target.rename(backup)
            try:
                shutil.move(str(lo_root), str(target))
            except Exception:
                if backup is not None and backup.exists() and not target.exists():
                    backup.rename(target)
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            if find_soffice(self.root) is None:
                raise RuntimeError("安装完成但未找到 tools/libreoffice/program/soffice.exe")
            self._set("done", 100, "LibreOffice 安装完成")
        except (HTTPError, URLError, TimeoutError, OSError, RuntimeError,
                subprocess.SubprocessError) as exc:
            detail = str(exc).strip() or type(exc).__name__
            self._set("failed", self._snapshot()[1], f"安装失败：{detail}")
            part.unlink(missing_ok=True)
        except Exception as exc:  # 兜底，不让后台线程静默死掉
            self._set("failed", self._snapshot()[1],
                      f"安装失败：{type(exc).__name__}: {exc}")
            part.unlink(missing_ok=True)
        finally:
            if verified and self._snapshot()[0] == "done":
                msi.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    def _download(self, msi: Path, part: Path) -> None:
        self._set("downloading", 1, "正在连接官方下载站")
        req = Request(self.spec.url, headers={
            "User-Agent": "OmniForm/1.0 (+https://github.com/)",
            "Accept": "application/octet-stream",
        })
        with urlopen(req, timeout=60) as resp, open(part, "wb") as out:
            total = int(resp.headers.get("Content-Length") or 0)
            done = 0
            last = 0.0
            while True:
                chunk = resp.read(1 << 20)
                if not chunk:
                    break
                out.write(chunk)
                done += len(chunk)
                pct = 5 + int(65 * done / total) if total else min(70, 5 + done // (4 << 20))
                now = time.time()
                if now - last >= 0.5:
                    last = now
                    got = f"{done / (1 << 20):.0f}MB"
                    size = f"/{total / (1 << 20):.0f}MB" if total else ""
                    self._set("downloading", pct, f"正在下载 {got}{size}")
        part.replace(msi)
