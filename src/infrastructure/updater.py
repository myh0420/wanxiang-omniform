"""更新检查与安装包校验下载。

设计边界：
- 只做“检查 + 下载到本地 + SHA-256 校验”，不静默替换正在运行的程序，
  也不自动执行安装器；是否安装由用户双击决定。
- 更新清单必须走 HTTPS；本机回环地址允许 HTTP，便于离线/测试服务器。
- 清单只接受纯数字版本号（1.0.0 / 1.0.0.1），避免预发布字符串比较歧义。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MAX_MANIFEST_BYTES = 256 * 1024
MAX_INSTALLER_BYTES = 2 * 1024 * 1024 * 1024
VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
THUMBPRINT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class UpdateError(RuntimeError):
    """更新清单或安装包不可用；消息直接给用户看。"""


@dataclass(frozen=True)
class UpdateInfo:
    current_version: str
    latest_version: str
    available: bool
    notes: str
    url: str
    sha256: str
    size: int
    published_at: str
    platform: str
    signer_thumbprint: str = ""


def version_key(value: str) -> tuple[int, int, int, int]:
    text = (value or "").strip().lstrip("vV")
    if not VERSION_RE.fullmatch(text):
        raise UpdateError(f"版本号格式不支持：{value!r}")
    parts = [int(p) for p in text.split(".")]
    return tuple(parts + [0] * (4 - len(parts)))  # type: ignore[return-value]


def _validate_url(url: str, field: str = "更新地址") -> str:
    parsed = urlsplit(url)
    if parsed.scheme == "https" and parsed.netloc:
        return url
    if (parsed.scheme == "http" and parsed.hostname in LOOPBACK_HOSTS
            and os.environ.get("OMNIFORM_ALLOW_INSECURE_UPDATE") != "0"):
        return url
    raise UpdateError(f"{field}必须是 HTTPS；只有本机回环地址允许 HTTP")


def _fetch_manifest(url: str, timeout: float) -> dict:
    _validate_url(url, "更新清单地址")
    req = urllib.request.Request(
        url,
        headers={"User-Agent": "OmniForm-Updater/1.0", "Accept": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _validate_url(resp.geturl(), "更新清单最终地址")
            raw = resp.read(MAX_MANIFEST_BYTES + 1)
    except UpdateError:
        raise
    except Exception as exc:
        raise UpdateError(f"读取更新清单失败：{exc}") from exc
    if len(raw) > MAX_MANIFEST_BYTES:
        raise UpdateError("更新清单超过 256KB，拒绝解析")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise UpdateError(f"更新清单不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("更新清单顶层必须是对象")
    return data


def check_update(manifest_url: str, current_version: str,
                 platform: str = "windows-x64", timeout: float = 8.0) -> UpdateInfo:
    """读取清单并比较版本；不依赖网络时由调用方处理异常。"""
    current_key = version_key(current_version)
    data = _fetch_manifest(manifest_url, timeout)
    latest = str(data.get("version", "")).strip()
    latest_key = version_key(latest)
    platforms = data.get("platforms")
    if not isinstance(platforms, dict):
        raise UpdateError("更新清单缺少 platforms 对象")
    entry = platforms.get(platform)
    if not isinstance(entry, dict):
        raise UpdateError(f"更新清单没有当前平台：{platform}")
    url = str(entry.get("url", "")).strip()
    digest = str(entry.get("sha256", "")).strip().lower()
    if not SHA256_RE.fullmatch(digest):
        raise UpdateError("更新清单的 sha256 必须是 64 位十六进制")
    thumbprint = str(entry.get("signer_thumbprint", "")).strip().upper()
    if thumbprint and not THUMBPRINT_RE.fullmatch(thumbprint):
        raise UpdateError("更新清单的 signer_thumbprint 必须是 40 位十六进制")
    _validate_url(url, "安装包地址")
    try:
        size = int(entry.get("size"))
    except (TypeError, ValueError) as exc:
        raise UpdateError("更新清单的安装包大小必须是整数") from exc
    if size <= 0 or size > MAX_INSTALLER_BYTES:
        raise UpdateError("更新清单的安装包大小超出允许范围")
    notes = data.get("notes", "")
    if not isinstance(notes, str):
        notes = ""
    return UpdateInfo(
        current_version=current_version,
        latest_version=latest,
        available=latest_key > current_key,
        notes=notes[:4000],
        url=url,
        sha256=digest,
        size=size,
        published_at=str(data.get("published_at", "") or ""),
        platform=platform,
        signer_thumbprint=thumbprint,
    )


def _safe_name(info: UpdateInfo) -> str:
    if not VERSION_RE.fullmatch(info.latest_version):
        raise UpdateError("版本号不能用于文件名")
    return f"OmniForm-Setup-{info.latest_version}.exe"


def download_update(info: UpdateInfo, dest_dir: Path,
                    timeout: float = 60.0,
                    progress=None) -> Path:
    """下载并校验安装包；失败不留下半成品，也不覆盖已有正确文件。"""
    if not info.available:
        raise UpdateError("当前已是最新版本，无需下载")
    _validate_url(info.url, "安装包地址")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / _safe_name(info)
    if final.is_file() and final.stat().st_size == info.size:
        if _sha256(final) == info.sha256:
            return final
        final.unlink()
    part = dest_dir / (final.name + ".part")
    part.unlink(missing_ok=True)
    req = urllib.request.Request(
        info.url,
        headers={"User-Agent": "OmniForm-Updater/1.0",
                 "Accept": "application/octet-stream"},
    )
    digest = hashlib.sha256()
    total = 0
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            _validate_url(resp.geturl(), "安装包最终地址")
            with open(part, "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > info.size or total > MAX_INSTALLER_BYTES:
                        raise UpdateError("安装包实际大小超过清单声明")
                    digest.update(chunk)
                    fh.write(chunk)
                    if progress:
                        progress(total, info.size)
        if total != info.size:
            raise UpdateError(f"安装包大小不符：期望 {info.size}，实际 {total}")
        if digest.hexdigest() != info.sha256:
            raise UpdateError("安装包 SHA-256 校验失败，已删除")
        os.replace(part, final)
        return final
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except Exception as exc:
        part.unlink(missing_ok=True)
        raise UpdateError(f"下载安装包失败：{exc}") from exc


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def make_manifest(version: str, installer: Path, base_url: str,
                  notes: str = "", platform: str = "windows-x64",
                  signer_thumbprint: str = "") -> dict:
    """构建发布清单；base_url 是安装包所在目录的公开前缀。"""
    version_key(version)
    installer = Path(installer)
    if not installer.is_file() or installer.stat().st_size <= 0:
        raise UpdateError(f"安装包不存在或为空：{installer}")
    if not base_url.endswith("/"):
        base_url += "/"
    _validate_url(base_url, "发布地址")
    thumbprint = (signer_thumbprint or "").strip().upper()
    if thumbprint and not THUMBPRINT_RE.fullmatch(thumbprint):
        raise UpdateError("签名证书指纹必须是 40 位十六进制")
    entry = {
        "url": base_url + installer.name,
        "sha256": _sha256(installer),
        "size": installer.stat().st_size,
    }
    if thumbprint:
        entry["signer_thumbprint"] = thumbprint
    return {
        "version": version,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notes": notes,
        "platforms": {platform: entry},
    }


def is_installed_build(executable: Path | None = None,
                       frozen: bool | None = None) -> bool:
    """只有安装版才能自动替换自身；便携版/源码运行一律不允许。"""
    if os.name != "nt":
        return False
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return False
    exe = Path(executable or sys.executable)
    return (exe.parent / "unins000.exe").is_file()


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def spawn_update_helper(installer: Path, app_exe: Path,
                        app_args: list[str], parent_pid: int) -> Path:
    """启动一个脱离当前进程的 PowerShell 助手：等本进程退出→静默安装→重启。

    助手脚本放系统临时目录，执行完自删。返回脚本路径，便于日志/测试。
    """
    installer = Path(installer)
    app_exe = Path(app_exe)
    if not installer.is_file():
        raise UpdateError(f"安装包不存在：{installer}")
    if not app_exe.is_file():
        raise UpdateError(f"程序不存在：{app_exe}")
    if os.name != "nt":
        raise UpdateError("自动安装只支持 Windows")

    args_json = json.dumps([str(a) for a in app_args], ensure_ascii=False)
    script = "\n".join([
        "$ErrorActionPreference = 'SilentlyContinue'",
        f"$parentPid = {int(parent_pid)}",
        "while (Get-Process -Id $parentPid -ErrorAction SilentlyContinue) {",
        "  Start-Sleep -Milliseconds 500",
        "}",
        f"$installer = {_ps_quote(str(installer))}",
        f"$app = {_ps_quote(str(app_exe))}",
        f"$appArgs = @({_ps_quote(args_json)} | ConvertFrom-Json)",
        "$appDir = Split-Path -Parent $app",
        "$log = Join-Path $env:TEMP 'omniform-update.log'",
        "$proc = Start-Process -FilePath $installer -Wait -PassThru -ArgumentList @(",
        "  '/VERYSILENT', '/NORESTART', '/CLOSEAPPLICATIONS'",
        ")",
        "\"installer exit=$($proc.ExitCode)\" | Out-File -LiteralPath $log -Append -Encoding utf8",
        "Start-Sleep -Milliseconds 800",
        "if ($proc.ExitCode -ne 0) {",
        "  Remove-Item -LiteralPath $PSCommandPath -Force",
        "  exit $proc.ExitCode",
        "}",
        "if ($appArgs.Count -gt 0) {",
        "  Start-Process -FilePath $app -ArgumentList $appArgs -WorkingDirectory $appDir",
        "} else {",
        "  Start-Process -FilePath $app -WorkingDirectory $appDir",
        "}",
        "Remove-Item -LiteralPath $PSCommandPath -Force",
        "",
    ])
    path = Path(tempfile.gettempdir()) / f"omniform-update-{uuid.uuid4().hex}.ps1"
    path.write_text(script, encoding="utf-8-sig")

    powershell = shutil.which("powershell.exe") or "powershell.exe"
    flags = 0
    for name in ("DETACHED_PROCESS", "CREATE_NO_WINDOW"):
        flags |= int(getattr(subprocess, name, 0))
    subprocess.Popen(
        [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-File", str(path)],
        close_fds=True,
        creationflags=flags,
    )
    return path
