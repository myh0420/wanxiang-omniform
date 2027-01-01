"""可选引擎管理：按需下载并安装 LibreOffice。

打包版不再内置 1.6GB 的 LibreOffice，只在用户第一次使用 docx → PDF 时
提示安装。安装包固定为官方原件，下载后校验 SHA-256：

- Windows x86-64：官方 MSI，用 msiexec /a 解包到 tools/libreoffice/；
- Linux x86-64：官方 deb 打包（42 个 .deb），用 dpkg-deb -x 逐个解开
  拼成同一棵树，同样落在 tools/libreoffice/，不需要 root。

两者都不需要管理员/root 权限。macOS 不做自动安装：LibreOffice 的 .app
带签名与公证，从 dmg 里拷进项目目录会被 Gatekeeper 隔离，正确做法是
``brew install --cask libreoffice``，所以只在状态里给这条提示。

设计边界：
- 自动安装只覆盖 Windows x86-64 与 Linux x86-64；其它平台提示系统包管理器。
- 不执行用户提供的任意 URL/安装包，下载地址和校验值写在代码里。
- 装完必须真跑一次 ``soffice --version``，跑不起来就算失败。
- 失败不覆盖已有可用引擎；半成品放 tools/.libreoffice-staging-*，结束清理。
"""
from __future__ import annotations

import hashlib
import importlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError

from infrastructure.engines.downloader import (
    DownloadError,
    describe_partial,
)
from infrastructure.engines.downloader import download as download_file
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

# PyArrow 官方 wheel：cp314 / Windows x86-64，和发布用 Python 版本一致。
# 只解包，不跑 pip；安装到 tools/pyarrow，运行时由 columnar 模块挂到 sys.path。
PYARROW = EngineSpec(
    key="pyarrow",
    name="PyArrow（Parquet / ORC）",
    version="26.0.1",
    url=("https://files.pythonhosted.org/packages/1c/18/"
         "2cd453cc2e282d465e9c9b60834d6ca17601dc08e2d402751cb40af92356/"
         "pyarrow-26.0.1-cp314-cp314-win_amd64.whl"),
    sha256="492dc499097968e51cac46e03e0054c68dd3c5f39d75098343f5ad05ec79f7df",
    filename="pyarrow-26.0.1-cp314-cp314-win_amd64.whl",
    download_mb=30,
)

# JPEG XL 官方插件 wheel：cp314 / Windows x86-64；只解包到 tools/jxl，
# 导入 pillow_jxl 时会把读写器注册给 Pillow。
JXL = EngineSpec(
    key="jxl",
    name="JPEG XL（pillow-jxl-plugin）",
    version="1.3.8",
    url=("https://files.pythonhosted.org/packages/47/77/"
         "0f0297c265f1743784b6d1df719e62e49dabd1d9ede8efb0a9ba93174293/"
         "pillow_jxl_plugin-1.3.8-cp314-cp314-win_amd64.whl"),
    sha256="6b23c83aabf4615b92ae609293d8597ca1a8d14d01ab16c703bb3a3df359796b",
    filename="pillow_jxl_plugin-1.3.8-cp314-cp314-win_amd64.whl",
    download_mb=5,
)

# Linux 官方只发 deb 打包（42 个 .deb 压成一个 tar.gz），没有便携 tar。
# 用 dpkg-deb -x 免 root 解到 tools/libreoffice，拼出的树和装好的系统包等价。
LIBREOFFICE_LINUX = EngineSpec(
    key="libreoffice",
    name="LibreOffice",
    version="26.8.3",
    url=("https://download.documentfoundation.org/libreoffice/stable/26.8.3/"
         "deb/x86_64/LibreOffice_26.8.3_Linux_x86-64_deb.tar.gz"),
    sha256="e7cd3538e85818ff9dd9bb65386769fde927011242aace5a144989f4000dcabf",
    filename="LibreOffice_26.8.3_Linux_x86-64_deb.tar.gz",
    download_mb=211,
)

MACOS_INSTALL_HINT = "macOS 请用 Homebrew 安装：brew install --cask libreoffice"

# MSI 解包约 1.6GB、deb 打包解出约 1.4GB，留 3GB 才够周转。
_NEED_FREE_BYTES = 3_000_000_000

_ACTIVE = {"downloading", "verifying", "extracting"}


def default_engine_spec() -> EngineSpec:
    """按平台挑 LibreOffice 安装包：Windows 用 MSI，Linux 用 deb 打包。"""
    if sys.platform.startswith("linux"):
        return LIBREOFFICE_LINUX
    return LIBREOFFICE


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


def _soffice_in(lo_root: Path) -> Path | None:
    """在一个"已经解出来"的 LibreOffice 根里找可执行文件。"""
    names = (("soffice.com", "soffice.exe") if os.name == "nt"
             else ("soffice", "libreoffice"))
    for name in names:
        for candidate in (lo_root / "program" / name, lo_root / name):
            if candidate.is_file():
                return candidate
    return None


def verify_soffice(exe: Path, timeout: int = 240) -> str:
    """真跑一次 --version，返回版本串；跑不起来就抛错。

    只查"文件在不在"不算装好：缺共享库、解包少了一个包、macOS 被隔离
    属性挡住，都会让 soffice 起不来。这种"装好了"等于没装，必须当场发现。
    """
    profile = Path(tempfile.gettempdir()) / f"omniform-lo-probe-{uuid.uuid4().hex[:8]}"
    profile.mkdir(parents=True, exist_ok=True)
    cmd = [str(exe), "--headless", "--norestore",
           f"-env:UserInstallation={profile.as_uri()}", "--version"]
    try:
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"soffice --version 超时（{timeout}s），安装包可能不完整") from exc
    except OSError as exc:
        raise RuntimeError(f"soffice 无法启动：{exc}") from exc
    finally:
        shutil.rmtree(profile, ignore_errors=True)
    out = "\n".join(x for x in ((proc.stdout or ""), (proc.stderr or "")) if x).strip()
    line = next((ln.strip() for ln in out.splitlines() if "LibreOffice" in ln), "")
    if proc.returncode != 0 or not line:
        tail = out.splitlines()[-1].strip() if out else "无输出"
        raise RuntimeError(f"soffice 自检失败（退出码 {proc.returncode}）：{tail}")
    return line


def _safe_extract(tar: tarfile.TarFile, member: tarfile.TarInfo, dest: Path) -> None:
    try:
        tar.extract(member, dest, filter="data")
    except TypeError:                    # Python < 3.12 没有 filter 参数
        tar.extract(member, dest)


def _run_dpkg(args: list[str], timeout: int = 900) -> None:
    proc = subprocess.run(args, capture_output=True, text=True,
                          encoding="utf-8", errors="replace", timeout=timeout)
    if proc.returncode != 0:
        lines = (proc.stderr or proc.stdout or "").strip().splitlines() or ["无输出"]
        raise RuntimeError(f"dpkg-deb 解包失败（{Path(args[2]).name}）：{lines[-1].strip()}")


def _soffice_in_root(root: Path) -> Path | None:
    for pattern in ("opt/*/program/soffice", "*/program/soffice", "opt/*/soffice"):
        for found in root.glob(pattern):
            if found.is_file():
                return found
    for found in root.rglob("soffice"):
        if found.is_file() and found.parent.name == "program":
            return found
    return None


def extract_deb_bundle(archive: Path, target: Path, *, runner=None,
                       timeout: int = 900) -> Path:
    """解开官方 Linux deb 打包，返回 LibreOffice 根目录（含 program/soffice）。

    官方 Linux 只把 42 个 .deb 压成 tar.gz 发出来，不是便携 tar：
    ``program/`` 在 core 包里，``share/`` 分散在别的包里，必须全部
    ``dpkg-deb -x`` 到同一个 root 才拼得出完整安装树。
    """
    dpkg = shutil.which("dpkg-deb")
    if runner is None and not dpkg:
        raise RuntimeError("找不到 dpkg-deb，无法解开官方 Linux 安装包")
    run = runner or (lambda args: _run_dpkg(args, timeout=timeout))

    work = target / "debs"
    work.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:gz") as tar:
        members = [m for m in tar.getmembers()
                   if m.isfile() and m.name.endswith(".deb")]
        if not members:
            raise RuntimeError("官方安装包里没有找到 .deb，包结构可能变了")
        for member in members:
            member.name = Path(member.name).name        # 压成单层，顺带挡掉路径穿越
            if member.name in ("", ".", ".."):
                continue
            _safe_extract(tar, member, work)

    debs = sorted(work.glob("*.deb"))
    root = target / "root"
    root.mkdir(parents=True, exist_ok=True)
    for deb in debs:
        run([str(dpkg or "dpkg-deb"), "-x", str(deb), str(root)])
    found = _soffice_in_root(root)
    if found is None:
        raise RuntimeError("deb 全部解开后仍没找到 program/soffice，安装包可能不完整")
    return found.parent.parent if found.parent.name == "program" else found.parent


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


def tree_size(path: Path) -> int:
    """目录里所有常规文件加起来多少字节（读不到的跳过，不为了让数字好看去报错）。

    用 `os.scandir` 而不是 `Path.rglob`：同一棵 LibreOffice（1.9 万个文件、1.6 GB）
    实测 rglob 要 219 秒、scandir 30 秒，前者每个文件都多绕几层 PurePath 对象。
    即便是后者也够慢，所以调用方（`engines path --size`）把它做成显式开关。
    """
    total = 0
    stack = [str(path)]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as it:
                for entry in it:
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(entry.path)      # 不跟软链接/目录联接，防止绕圈
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def uninstall_tree(manager) -> dict:
    """删掉「自动装进来的那个目录」，返回删了什么、腾了多少。

    只删 `tools/<引擎名>` 这一层：系统包管理器装的、用户自己放别处的、pip 装进
    解释器的，都不是我们的东西，一个字节都不碰。删完顺手把 `sys.path` 里指向它的
    那条摘掉——同一进程里后面再探一次，就不会还从已删目录里认出一个「就位」。
    腾出的空间用「删前删后的磁盘剩余差」算，不再先遍历一遍几万个文件（实测 30 秒）。
    """
    if getattr(manager, "_state", "idle") in _ACTIVE:
        return {"removed": False, "reason": "busy", "path": "", "freed_mb": 0.0,
                "detail": ""}
    target = Path(manager.install_dir())
    if not target.is_dir():
        return {"removed": False, "reason": "absent", "path": str(target),
                "freed_mb": 0.0, "detail": ""}
    tools = Path(manager.root) / "tools"
    try:
        inside = target.parent.resolve() == tools.resolve() and target.name not in ("", ".", "..")
    except OSError:
        inside = False
    if not inside:
        # 目录形状不对就别动手：宁可不删，也不删到 tools 外面去
        return {"removed": False, "reason": "refused", "path": str(target),
                "freed_mb": 0.0, "detail": "安装目录不在 tools/ 下，出于安全没有删除"}
    try:
        free_before = shutil.disk_usage(tools).free
    except OSError:
        free_before = 0
    # 先整目录改名再删：Windows 上 soffice.bin 开着、杀毒在扫都会让 rmtree 半路失败，
    # 直接 rmtree 会在 tools/<引擎名> 里留下「一半还在」的树——探测会认成还装着、实际已经坏了。
    # 改名只是挪目录项，瞬时完成；改成了这个引擎就算「从这一层消失」，剩下的慢慢清。
    trash = tools / f".trash-{target.name}-{uuid.uuid4().hex[:8]}"
    try:
        target.rename(trash)
    except OSError as exc:
        return {"removed": False, "reason": "locked", "path": str(target),
                "freed_mb": 0.0, "detail": str(exc)}
    leftover = ""
    try:
        shutil.rmtree(trash)
    except OSError as exc:
        # 名字已经摘掉了，删不掉的按「残留」报出来，别假装干净
        shutil.rmtree(trash, ignore_errors=True)
        if trash.exists():
            leftover = (f"{exc}；剩下的在 {trash}，关掉占用它的程序后可手动删除")
    freed = 0.0
    if free_before:
        try:
            freed = round((shutil.disk_usage(tools).free - free_before) / 1_000_000, 1)
        except OSError:
            freed = 0.0
    for entry in list(sys.path):
        try:
            if Path(entry) == target:
                sys.path.remove(entry)
        except (OSError, ValueError):
            continue
    return {"removed": True, "reason": "removed", "path": str(target),
            "freed_mb": max(0.0, freed), "detail": leftover}


class EngineManager:
    """单引擎安装管理器；Web 进程内共用一个实例。"""

    def __init__(self, root: Path | None = None,
                 spec: EngineSpec | None = None) -> None:
        self.root = Path(root) if root is not None else BASE_ROOT
        self.spec = spec or default_engine_spec()
        self._lock = threading.Lock()
        self._state = "idle"
        self._progress = 0
        self._message = ""
        self._started_at = 0.0

    def _installable(self) -> bool:
        machine = platform.machine().lower()
        if sys.platform == "win32":
            return machine in ("amd64", "x86_64")
        if sys.platform.startswith("linux"):
            # 官方 Linux 包就是一摞 .deb，靠 dpkg-deb 免 root 解开；
            # Fedora/Arch 上没有 dpkg-deb，只能走系统包管理器。
            return (machine in ("x86_64", "amd64")
                    and shutil.which("dpkg-deb") is not None)
        return False

    def _missing_hint(self) -> str:
        if self._installable():
            if sys.platform.startswith("linux"):
                return (f"未安装，可下载官方 deb 包（约 {self.spec.download_mb}MB，"
                        "免 root 解到 tools/libreoffice）")
            return "未安装，可下载官方安装包"
        if sys.platform == "darwin":
            return MACOS_INSTALL_HINT
        if sys.platform.startswith("linux"):
            if platform.machine().lower() not in ("x86_64", "amd64"):
                return "自动安装只带 x86-64 包，请用系统包管理器安装 LibreOffice"
            return ("本机没有 dpkg-deb，请用系统包管理器安装 LibreOffice"
                    "（Debian/Ubuntu 用 apt，Fedora 用 dnf）")
        return "自动安装只支持 Windows x86-64 与 Linux x86-64，请用系统包管理器安装 LibreOffice"

    def _set(self, state: str, progress: int, message: str) -> None:
        with self._lock:
            self._state = state
            self._progress = max(0, min(100, int(progress)))
            self._message = message

    def _snapshot(self) -> tuple[str, int, str]:
        with self._lock:
            return self._state, self._progress, self._message

    def install_dir(self) -> Path:
        """自动装的那份落在哪：`tools/libreoffice`。系统装的、别处放的不算。"""
        return self.root / "tools" / "libreoffice"

    def uninstall(self) -> dict:
        return uninstall_tree(self)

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
            message = self._missing_hint()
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
            self._set("failed", 0, self._missing_hint())
            return self.status()
        with self._lock:
            active = self._state in _ACTIVE
            if not active:
                self._state = "downloading"
                self._progress = 0
                # 上一次断在半路时，先告诉人「会接着下、还差多少」，别让人以为要从头来
                partial = describe_partial(
                    self.root / "data" / "downloads" / "libreoffice" / self.spec.filename)
                self._message = (f"接着下上次没下完的：{partial}" if partial
                                 else "准备下载官方安装包")
                self._started_at = time.time()
        if active:
            return self.status()
        threading.Thread(target=self._worker, name="lo-installer", daemon=True).start()
        return self.status()

    def _extract(self, package: Path, staging: Path) -> Path:
        if sys.platform == "win32":
            return admin_extract_msi(package, staging)
        return extract_deb_bundle(package, staging)

    def _worker(self) -> None:
        downloads = self.root / "data" / "downloads" / "libreoffice"
        staging = self.root / "tools" / f".libreoffice-staging-{uuid.uuid4().hex[:8]}"
        package = downloads / self.spec.filename
        part = downloads / f"{self.spec.filename}.part"
        verified = False
        try:
            downloads.mkdir(parents=True, exist_ok=True)
            free = shutil.disk_usage(self.root).free
            if free < _NEED_FREE_BYTES:
                raise RuntimeError(
                    f"磁盘剩余空间不足 {_NEED_FREE_BYTES // 1_000_000_000}GB，"
                    "无法下载并解压 LibreOffice")
            if package.is_file() and sha256_file(package) == self.spec.sha256:
                verified = True
                self._set("verifying", 72, "安装包已存在，校验通过")
            else:
                self._download(package, part)
                self._set("verifying", 72, "正在校验安装包")
                if sha256_file(package) != self.spec.sha256:
                    package.unlink(missing_ok=True)
                    raise RuntimeError("安装包 SHA-256 校验失败，已删除，请重试")
                verified = True
            self._set("extracting", 80, "正在解压安装包")
            lo_root = self._extract(package, staging)
            exe = _soffice_in(lo_root)
            if exe is None:
                raise RuntimeError("安装包解包后没找到 soffice 可执行文件")
            self._set("extracting", 90, "正在试跑一次 LibreOffice 自检")
            version = verify_soffice(exe)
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
                raise RuntimeError("安装完成但未找到 tools/libreoffice/program 下的 soffice")
            self._set("done", 100, f"LibreOffice 安装完成（{version}）")
        except DownloadError as exc:
            hint = describe_partial(package)
            tail = f"（{hint}，下次点安装会接着下）" if hint else ""
            self._set("failed", self._snapshot()[1], f"下载失败：{exc}{tail}")
            # 半成品故意留着：它是续传的依据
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
                package.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    def _download(self, package: Path, part: Path) -> None:
        """221MB/359MB 的安装包走断点续传：断一次不用从头再来。"""
        self._set("downloading", 5, "正在连接官方下载站")
        download_file(
            self.spec.url, package, part=part,
            report=lambda pct, msg: self._set(
                "downloading", 5 + int(65 * pct / 100), msg),
        )


class PyArrowManager:
    """可选 wheel 引擎：下载官方 wheel、解包到 tools/<target>。

    不执行 pip，也不改系统 Python：只把 wheel 里的包目录解出来，
    转换进程启动时由对应的引擎模块（columnar / jxl）加进 ``sys.path``。
    这样主包不带大依赖，需要该格式的用户再按需装。
    """

    spec_default = PYARROW
    package = "pyarrow"
    target_name = "pyarrow"
    label = "PyArrow"
    extra = "columnar"
    need_mb = 350
    status_module = "infrastructure.engines.columnar"

    def __init__(self, root: Path | None = None,
                 spec: EngineSpec | None = None) -> None:
        self.root = Path(root) if root is not None else BASE_ROOT
        self.spec = spec or self.spec_default
        self._lock = threading.Lock()
        self._state = "idle"
        self._progress = 0
        self._message = ""

    def _target(self) -> Path:
        return self.root / "tools" / self.target_name

    def install_dir(self) -> Path:
        """自动装的那份落在哪：`tools/<引擎名>`（pip 装进解释器的不算）。"""
        return self._target()

    def uninstall(self) -> dict:
        return uninstall_tree(self)

    def _installable(self) -> bool:
        return (sys.platform == "win32"
                and platform.machine().lower() in ("amd64", "x86_64")
                and sys.version_info[:2] == (3, 14))

    def _set(self, state: str, progress: int, message: str) -> None:
        with self._lock:
            self._state = state
            self._progress = max(0, min(100, int(progress)))
            self._message = message

    def _snapshot(self) -> tuple[str, int, str]:
        with self._lock:
            return self._state, self._progress, self._message

    def _probe(self) -> tuple[bool, str, str]:
        module = importlib.import_module(self.status_module)
        return module.available(), module.module_path(), module.version()

    def status(self) -> dict:
        ready, path, version = self._probe()
        state, progress, message = self._snapshot()
        if ready and state not in _ACTIVE:
            progress = 100
            if state != "done":
                state = "idle"
                message = "已就位"
            source = "bundled" if path and self._target() in Path(path).parents else "python"
        elif not ready and state == "idle":
            path = ""
            source = "missing"
            message = ("未安装，可下载官方 wheel" if self._installable()
                       else f'请执行 pip install "wanxiang-omniform[{self.extra}]"')
        else:
            source = "bundled" if path and self._target() in Path(path).parents else "missing"
        if not ready and state == "done":
            state, message = "failed", f"安装结束但无法导入 {self.package}，请重试"
        return {
            "id": self.spec.key,
            "name": self.spec.name,
            "path": path,
            "ready": ready,
            "optional": True,
            "source": source,
            "version": version or self.spec.version,
            "installable": self._installable(),
            "download_mb": self.spec.download_mb,
            "state": state if not ready else ("done" if state == "done" else "idle"),
            "progress": progress,
            "message": message,
        }

    def start_install(self) -> dict:
        ready, _, _ = self._probe()

        if ready:
            return self.status()
        if not self._installable():
            self._set("failed", 0,
                      "自动安装仅支持 Windows x86-64 + Python 3.14；"
                      f'其它环境请执行 pip install "wanxiang-omniform[{self.extra}]"')
            return self.status()
        with self._lock:
            active = self._state in _ACTIVE
            if not active:
                self._state = "downloading"
                self._progress = 0
                # 同上：有半成品就先说清楚会接着下，失败文案里的那段提示别等失败才看见
                partial = self._partial_hint()
                self._message = (f"接着下上次没下完的：{partial}" if partial
                                 else "准备下载官方 wheel")
        if active:
            return self.status()
        threading.Thread(target=self._worker,
                         name=f"{self.target_name}-installer",
                         daemon=True).start()
        return self.status()

    def _worker(self) -> None:
        downloads = self.root / "data" / "downloads" / self.target_name
        staging = self.root / "tools" / f".{self.target_name}-staging-{uuid.uuid4().hex[:8]}"
        wheel = downloads / self.spec.filename
        part = downloads / f"{self.spec.filename}.part"
        verified = False
        try:
            downloads.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < self.need_mb * 1_000_000:
                raise RuntimeError(
                    f"磁盘剩余空间不足 {self.need_mb}MB，无法解压 {self.label}"
                )
            if wheel.is_file() and sha256_file(wheel) == self.spec.sha256:
                verified = True
                self._set("verifying", 72, "安装包已存在，校验通过")
            else:
                self._download(wheel, part)
                self._set("verifying", 72, "正在校验安装包")
                if sha256_file(wheel) != self.spec.sha256:
                    wheel.unlink(missing_ok=True)
                    raise RuntimeError("安装包 SHA-256 校验失败，已删除，请重试")
                verified = True
            self._set("extracting", 82, f"正在解包 {self.label}")
            staging.mkdir(parents=True, exist_ok=True)
            with zipfile.ZipFile(wheel) as zf:
                base = staging.resolve()
                for info in zf.infolist():
                    dest = (staging / info.filename).resolve()
                    if base != dest and base not in dest.parents:
                        raise RuntimeError("wheel 内含越界路径，已中止")
                zf.extractall(staging)
            if not (staging / self.package / "__init__.py").is_file():
                raise RuntimeError(f"wheel 解包后没有找到 {self.package} 包")
            target = self._target()
            backup = None
            if target.exists():
                backup = (self.root / "tools"
                          / f".{self.target_name}-old-{uuid.uuid4().hex[:8]}")
                target.rename(backup)
            try:
                shutil.move(str(staging), str(target))
            except Exception:
                if backup is not None and backup.exists() and not target.exists():
                    backup.rename(target)
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            if str(target) not in sys.path:
                sys.path.insert(0, str(target))
            try:
                importlib.import_module(self.package)
            except Exception as exc:
                shutil.rmtree(target, ignore_errors=True)
                raise RuntimeError(f"安装包已解压但无法导入：{type(exc).__name__}") from exc
            self._set("done", 100, f"{self.label} 安装完成")
        except DownloadError as exc:
            hint = self._partial_hint()
            tail = f"（{hint}，下次点安装会接着下）" if hint else ""
            self._set("failed", self._snapshot()[1], f"下载失败：{exc}{tail}")
        except (HTTPError, URLError, TimeoutError, OSError, RuntimeError,
                zipfile.BadZipFile) as exc:
            detail = str(exc).strip() or type(exc).__name__
            self._set("failed", self._snapshot()[1], f"安装失败：{detail}")
            part.unlink(missing_ok=True)
        except Exception as exc:  # 兜底，不让后台线程静默死掉
            self._set("failed", self._snapshot()[1],
                      f"安装失败：{type(exc).__name__}: {exc}")
            part.unlink(missing_ok=True)
        finally:
            if verified and self._snapshot()[0] == "done":
                wheel.unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    def _partial_hint(self) -> str:
        """失败提示里告诉用户「哪个包还差多少」——OCR 是多包，取第一个半成品。"""
        downloads = self.root / "data" / "downloads" / self.target_name
        specs = getattr(self, "specs", None) or (self.spec,)
        for spec in specs:
            hint = describe_partial(downloads / spec.filename)
            if hint:
                return f"{spec.name} {hint}"
        return ""

    def _download(self, wheel: Path, part: Path) -> None:
        """wheel 引擎同样走断点续传（共用 downloader）。"""
        self._set("downloading", 5, "正在连接 PyPI 官方文件站")
        download_file(
            self.spec.url, wheel, part=part,
            report=lambda pct, msg: self._set(
                "downloading", 5 + int(65 * pct / 100), msg),
        )


class JxlManager(PyArrowManager):
    """JPEG XL 可选引擎：解包 pillow-jxl-plugin 到 tools/jxl。"""

    spec_default = JXL
    package = "pillow_jxl"
    target_name = "jxl"
    label = "JPEG XL"
    extra = "jxl"
    need_mb = 50
    status_module = "infrastructure.engines.jxl"


# ---------------------------------------------------------------- OCR 附加包
# RapidOCR 链需要的包；主包已经带了 numpy / cv2 / PyYAML / Pillow，
# 这里只补缺的七个，下载量合计约 31MB，解包后约 200MB。
# 全部是 cp314 / win_amd64 官方 wheel，版本与仓库里的 venv 一致。
OCR_PACKS = (
    EngineSpec(
        key="ocr",
        name="RapidOCR（扫描件高精度识别）",
        version="1.2.3",
        url=("https://files.pythonhosted.org/packages/b7/ef/"
             "0df9a58310895ab357f85df67935af6a8fb98f0965c7476cee6fcb966a7e/"
             "rapidocr_onnxruntime-1.2.3-py3-none-any.whl"),
        sha256="c707d3a6eb72d13119afe9602d3cc36d8b2a4a4d74e9575cf1b0e67ed6a27819",
        filename="rapidocr_onnxruntime-1.2.3-py3-none-any.whl",
        download_mb=12,
    ),
    EngineSpec(
        key="ocr",
        name="onnxruntime",
        version="1.32.0",
        url=("https://files.pythonhosted.org/packages/da/50/"
             "bcc038601b4c044f07925ac11dc04e8ad4bbea87db9b4b3a2ac0823c6ddb/"
             "onnxruntime-1.32.0-cp314-cp314-win_amd64.whl"),
        sha256="2b08ee990d00ab2ee129c5e039f7339963335a4d76f5bd22bfb4f896ae1cec0a",
        filename="onnxruntime-1.32.0-cp314-cp314-win_amd64.whl",
        download_mb=16,
    ),
    EngineSpec(
        key="ocr",
        name="protobuf",
        version="6.33.1",
        url=("https://files.pythonhosted.org/packages/a6/79/"
             "8780a378c650e3df849b73de8b13cf5412f521ca2ff9b78a45c247029440/"
             "protobuf-6.33.1-cp310-abi3-win_amd64.whl"),
        sha256="923aa6d27a92bf44394f6abf7ea0500f38769d4b07f4be41cb52bd8b1123b9ed",
        filename="protobuf-6.33.1-cp310-abi3-win_amd64.whl",
        download_mb=0,
    ),
    EngineSpec(
        key="ocr",
        name="shapely",
        version="2.2.0",
        url=("https://files.pythonhosted.org/packages/0a/c1/"
             "b3acc1c764dff7e47485dd47fc7ff5fdc230257f02006fec049bf2b9449c/"
             "shapely-2.2.0-cp314-cp314-win_amd64.whl"),
        sha256="48dd1d961391f314ab7fa8812c86ca2a727bee2bdca1478730eacaea007da18e",
        filename="shapely-2.2.0-cp314-cp314-win_amd64.whl",
        download_mb=2,
    ),
    EngineSpec(
        key="ocr",
        name="pyclipper",
        version="1.4.0",
        url=("https://files.pythonhosted.org/packages/e3/d7/"
             "7f4354e69f10a917e5c7d5d72a499ef2e10945312f5e72c414a0a08d2ae4/"
             "pyclipper-1.4.0-cp314-cp314-win_amd64.whl"),
        sha256="6c317e182590c88ec0194149995e3d71a979cfef3b246383f4e035f9d4a11826",
        filename="pyclipper-1.4.0-cp314-cp314-win_amd64.whl",
        download_mb=0,
    ),
    EngineSpec(
        key="ocr",
        name="flatbuffers",
        version="25.9.23",
        url=("https://files.pythonhosted.org/packages/ee/1b/"
             "00a78aa2e8fbd63f9af08c9c19e6deb3d5d66b4dda677a0f61654680ee89/"
             "flatbuffers-25.9.23-py2.py3-none-any.whl"),
        sha256="255538574d6cb6d0a79a17ec8bc0d30985913b87513a01cce8bcdb6b4c44d0e2",
        filename="flatbuffers-25.9.23-py2.py3-none-any.whl",
        download_mb=0,
    ),
    EngineSpec(
        key="ocr",
        name="six",
        version="1.17.0",
        url=("https://files.pythonhosted.org/packages/b7/ce/"
             "149a00dd41f10bc29e5921b496af8b574d8413afcd5e30dfa0ed46c2cc5e/"
             "six-1.17.0-py2.py3-none-any.whl"),
        sha256="4721f391ed90541fddacab5acf947aa0d3dc7d27b2e1e8eda2be8970586c3274",
        filename="six-1.17.0-py2.py3-none-any.whl",
        download_mb=0,
    ),
)

# 主包已经带了这些包，附加包不再重复下载（否则会遮蔽包内版本）
OCR_PACK_SKIP = ("numpy", "cv2", "yaml", "PIL")


class OcrPackManager(PyArrowManager):
    """OCR 附加包：多个官方 wheel 解到同一个 tools/ocr 目录。

    与单 wheel 的区别只有三点：下载按总字节算进度、每个 wheel 单独校验、
    全部解开后再整体替换目录，避免出现「一半新一半旧」的半成品。
    """

    spec_default = OCR_PACKS[0]
    specs = OCR_PACKS
    package = "rapidocr_onnxruntime"
    target_name = "ocr"
    label = "RapidOCR 附加包"
    extra = "ocr"
    need_mb = 600
    status_module = "infrastructure.engines.ocrpack"
    artifact_label = "附加包"

    def __init__(self, root: Path | None = None,
                 spec: EngineSpec | None = None) -> None:
        super().__init__(root, spec)
        self.specs = type(self).specs

    def status(self) -> dict:  # noqa: D401 - 与父类同名同语义
        data = super().status()
        data["download_mb"] = sum(s.download_mb for s in self.specs) or 31
        data["version"] = self.specs[0].version
        data["name"] = "RapidOCR（扫描件高精度识别）"
        return data

    def _worker(self) -> None:
        downloads = self.root / "data" / "downloads" / self.target_name
        staging = self.root / "tools" / f".{self.target_name}-staging-{uuid.uuid4().hex[:8]}"
        total_bytes = max(1, sum(s.download_mb for s in self.specs)) << 20
        verified: list[Path] = []
        try:
            downloads.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.root).free < self.need_mb * 1_000_000:
                raise RuntimeError(
                    f"磁盘剩余空间不足 {self.need_mb}MB，无法解压 {self.label}"
                )
            done_bytes = 0
            for spec in self.specs:
                wheel = downloads / spec.filename
                part = downloads / f"{spec.filename}.part"
                if wheel.is_file() and sha256_file(wheel) == spec.sha256:
                    self._set("verifying", 5 + int(60 * done_bytes / total_bytes),
                              f"{spec.name} 已下载，校验通过")
                else:
                    self._download(wheel, part, spec,
                                   base_pct=5 + int(60 * done_bytes / total_bytes),
                                   span_pct=max(1, int(60 * (spec.download_mb << 20)
                                                    / total_bytes)))
                    self._set("verifying", 5 + int(60 * done_bytes / total_bytes),
                              f"正在校验 {spec.name}")
                    if sha256_file(wheel) != spec.sha256:
                        wheel.unlink(missing_ok=True)
                        raise RuntimeError(f"{spec.filename} 校验失败，已删除，请重试")
                verified.append(wheel)
                done_bytes += spec.download_mb << 20
            self._set("extracting", 72, f"正在解包 {self.label}")
            staging.mkdir(parents=True, exist_ok=True)
            base = staging.resolve()
            for wheel in verified:
                with zipfile.ZipFile(wheel) as zf:
                    for info in zf.infolist():
                        dest = (staging / info.filename).resolve()
                        if base != dest and base not in dest.parents:
                            raise RuntimeError("wheel 内含越界路径，已中止")
                    zf.extractall(staging)
            if not (staging / self.package / "__init__.py").is_file():
                raise RuntimeError(f"附加包解包后没有找到 {self.package}")
            target = self._target()
            backup = None
            if target.exists():
                backup = (self.root / "tools"
                          / f".{self.target_name}-old-{uuid.uuid4().hex[:8]}")
                target.rename(backup)
            try:
                shutil.move(str(staging), str(target))
            except Exception:
                if backup is not None and backup.exists() and not target.exists():
                    backup.rename(target)
                raise
            if backup is not None:
                shutil.rmtree(backup, ignore_errors=True)
            if str(target) not in sys.path:
                sys.path.insert(0, str(target))
            try:
                importlib.invalidate_caches()
                importlib.import_module(self.package)
            except Exception as exc:
                shutil.rmtree(target, ignore_errors=True)
                raise RuntimeError(f"附加包已解压但无法导入：{type(exc).__name__}") from exc
            self._set("done", 100, f"{self.label} 安装完成")
        except DownloadError as exc:
            hint = self._partial_hint()
            tail = f"（{hint}，下次点安装会接着下）" if hint else ""
            self._set("failed", self._snapshot()[1], f"下载失败：{exc}{tail}")
        except (HTTPError, URLError, TimeoutError, OSError, RuntimeError,
                zipfile.BadZipFile) as exc:
            detail = str(exc).strip() or type(exc).__name__
            self._set("failed", self._snapshot()[1], f"安装失败：{detail}")
        except Exception as exc:  # 兜底，不让后台线程静默死掉
            self._set("failed", self._snapshot()[1],
                      f"安装失败：{type(exc).__name__}: {exc}")
        finally:
            if self._snapshot()[0] == "done":
                for wheel in verified:
                    wheel.unlink(missing_ok=True)
            for spec in self.specs:
                (downloads / f"{spec.filename}.part").unlink(missing_ok=True)
            shutil.rmtree(staging, ignore_errors=True)

    def _download(self, wheel: Path, part: Path,
                  spec: EngineSpec | None = None,
                  base_pct: int = 1, span_pct: int = 60) -> None:
        """OCR 附加包是多个 wheel 顺序下：每个都单独续传，失败不影响已下完的。"""
        spec = spec or self.spec
        self._set("downloading", base_pct, f"正在下载 {spec.name}")
        download_file(
            spec.url, wheel, part=part,
            report=lambda pct, msg: self._set(
                "downloading", base_pct + int(span_pct * pct / 100),
                f"{spec.name} {msg}"),
        )

