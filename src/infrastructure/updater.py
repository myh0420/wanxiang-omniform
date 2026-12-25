"""更新检查、安装包校验下载与自动安装助手。

设计边界：
- 检查更新只读清单；下载只写 data/updates，并校验 SHA-256 与清单签名；
- 清单签名用 Ed25519，公钥随程序分发，生产 HTTPS 默认强制；
- 自动安装只在 Windows 安装版可用，必须由用户确认并验证 Authenticode；
- 下载支持 .part 断点续传；安装助手把过程写入 data/logs/update.log，
  并把结果写入 data/updates/status.json，供设置页显示和回滚判断。
"""
from __future__ import annotations

import hashlib
import json
import os
import platform as _platform
import re
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote, urlsplit

from infrastructure.update_signing import (
    UpdateSignatureError,
    verify_manifest,
)
from infrastructure.win_shell import powershell_env
from paths import BASE_ROOT
from version import __version__ as APP_VERSION

MAX_MANIFEST_BYTES = 256 * 1024
MAX_INSTALLER_BYTES = 2 * 1024 * 1024 * 1024
VERSION_RE = re.compile(r"^\d+(?:\.\d+){0,3}$")
SHA256_RE = re.compile(r"^[0-9a-fA-F]{64}$")
THUMBPRINT_RE = re.compile(r"^[0-9a-fA-F]{40}$")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}


class UpdateError(RuntimeError):
    """更新清单或安装包不可用；消息直接给用户看。"""


class IncompleteDownload(UpdateError):
    """下载提前结束；保留 .part，允许下一次续传。"""


@dataclass(frozen=True)
class UpdateAsset:
    """同一平台下的一个安装包（deb / AppImage / tar.gz / exe）。

    一个平台只有主下载时清单里不写 assets，客户端因此不必区分
    「只有一个包」和「只有一个包但还列了一遍」这两种写法。
    """

    name: str
    url: str
    sha256: str
    size: int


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
    publisher: str = ""
    signature_key_id: str = ""
    signed: bool = False
    assets: tuple[UpdateAsset, ...] = ()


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


def _is_loopback_url(url: str) -> bool:
    try:
        return urlsplit(url).hostname in LOOPBACK_HOSTS
    except ValueError:
        return False


_GITHUB_RELEASE_RE = re.compile(
    r"^https://github\.com/([^/]+)/([^/]+)/releases/(.+)$"
)


def _github_release_asset_url(url: str, timeout: float) -> str:
    """把 github.com 的 Release 资产地址解析成 api.github.com 资产地址。

    只对 github.com 生效；api.github.com 在 github.com 网页/下载域名被
    阻断时通常仍可访问，可作为不依赖第三方镜像的回退通道。
    支持三种地址：
      /releases/latest/download/<name>
      /releases/tag/<tag>/download/<name>
      /releases/download/<tag>/<name>
    """
    match = _GITHUB_RELEASE_RE.match(url)
    if not match:
        return ""
    owner, repo, rest = match.groups()
    if rest.startswith("latest/download/"):
        endpoint = f"https://api.github.com/repos/{owner}/{repo}/releases/latest"
        name = rest[len("latest/download/"):]
    elif rest.startswith("tag/"):
        tag, _, name = rest[len("tag/"):].partition("/download/")
        if not tag or not name:
            return ""
        endpoint = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
    elif rest.startswith("download/"):
        tag, _, name = rest[len("download/"):].partition("/")
        if not tag or not name:
            return ""
        endpoint = f"https://api.github.com/repos/{owner}/{repo}/releases/tags/{tag}"
    else:
        return ""
    name = unquote(name.split("?")[0])
    last_exc: Exception | None = None
    for attempt in range(2):
        try:
            req = urllib.request.Request(
                endpoint,
                headers={"User-Agent": "OmniForm-Updater/1.0",
                         "Accept": "application/vnd.github+json"},
            )
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = json.loads(resp.read(MAX_MANIFEST_BYTES).decode("utf-8"))
            for asset in data.get("assets", []):
                if asset.get("name") == name and asset.get("url"):
                    return str(asset["url"])
            return ""
        except Exception as exc:
            last_exc = exc
            if attempt == 0:
                time.sleep(1.0)
    if last_exc:
        return ""
    return ""


def _open_update_stream(url: str, headers: dict[str, str], timeout: float):
    """打开下载流；GitHub Release 优先走 api.github.com 资产地址。

    走 api 资产地址时必须显式要 octet-stream：GitHub 默认返回资产元数据
    JSON（name/size/url），拿到的是描述而不是文件内容，清单解析会失败。
    """
    api_url = _github_release_asset_url(url, timeout)
    if api_url:
        api_headers = dict(headers)
        api_headers["Accept"] = "application/octet-stream"
        try:
            req = urllib.request.Request(api_url, headers=api_headers)
            return urllib.request.urlopen(req, timeout=timeout)
        except Exception:
            pass
    req = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(req, timeout=timeout)


def _fetch_manifest(url: str, timeout: float) -> dict:
    _validate_url(url, "更新清单地址")
    # github.com 在部分网络下不可达，但 api.github.com 通常可用。
    # 优先走 Release Asset API 取同一个 update.json，签名校验不变。
    api_url = _github_release_asset_url(url, timeout)
    sources: list[tuple[str, str]] = []
    if api_url:
        sources.append((api_url, "application/octet-stream"))
    sources.append((url, "application/json"))

    raw = b""
    last_exc: Exception | None = None
    for source, accept in sources:
        for attempt in range(2):
            req = urllib.request.Request(
                source,
                headers={"User-Agent": "OmniForm-Updater/1.0",
                         "Accept": accept},
            )
            try:
                with urllib.request.urlopen(req, timeout=timeout) as resp:
                    _validate_url(resp.geturl(), "更新清单最终地址")
                    raw = resp.read(MAX_MANIFEST_BYTES + 1)
                break
            except UpdateError:
                raise
            except Exception as exc:
                last_exc = exc
                if attempt == 0:
                    time.sleep(0.5)
        if raw:
            break
    if not raw:
        raise UpdateError(f"读取更新清单失败：{last_exc}")
    if len(raw) > MAX_MANIFEST_BYTES:
        raise UpdateError("更新清单超过 256KB，拒绝解析")
    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:
        raise UpdateError(f"更新清单不是合法 JSON：{exc}") from exc
    if not isinstance(data, dict):
        raise UpdateError("更新清单顶层必须是对象")
    return data


BUILTIN_UPDATE_MANIFEST = (
    "https://github.com/myh0420/wanxiang-omniform-releases/"
    "releases/latest/download/update.json"
)


def default_manifest_url(cfg: Mapping | None = None,
                         frozen: bool | None = None) -> str:
    """清单地址的优先级：配置 > 环境变量 > 打包版内置。

    源码运行且没配任何一项时返回空串：开发机上不该悄悄连线上清单，
    否则调更新流程时容易把「本地改动」和「线上发版」搞混。
    """
    cfg = cfg or {}
    explicit = str(cfg.get("update_manifest_url", "") or "").strip()
    if explicit:
        return explicit
    env = os.environ.get("OMNIFORM_UPDATE_MANIFEST", "").strip()
    if env:
        return env
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    return BUILTIN_UPDATE_MANIFEST if frozen else ""


def platform_key(machine: str | None = None,
                 system: str | None = None) -> str:
    """更新清单里的平台键：windows-x64 / linux-arm64 / macos-arm64 ……

    键名刻意不和发布资产（`OmniForm-…-linux-amd64.deb`）保持一致：
    amd64 与 x64 指的是同一个东西，清单里只留 x64 一种写法，
    免得同一台机器因为叫法不同去查一个根本不存在的键。
    """
    raw_machine = (machine if machine is not None else _platform.machine()).lower()
    raw_system = (system if system is not None else sys.platform).lower()
    arch = {
        "x86_64": "x64", "amd64": "x64", "x64": "x64",
        "aarch64": "arm64", "arm64": "arm64",
        "i386": "x86", "i686": "x86", "x86": "x86",
    }.get(raw_machine, raw_machine or "unknown")
    if raw_system.startswith("win"):
        os_name = "windows"
    elif raw_system.startswith("darwin"):
        os_name = "macos"
    elif raw_system.startswith("linux"):
        os_name = "linux"
    else:
        os_name = raw_system.split("-")[0] or "unknown"
    return f"{os_name}-{arch}"


def check_update(manifest_url: str, current_version: str,
                 platform: str | None = None,
                 timeout: float = 30.0) -> UpdateInfo:
    """读取清单并比较版本；不依赖网络时由调用方处理异常。"""
    platform = platform or platform_key()
    current_key = version_key(current_version)
    data = _fetch_manifest(manifest_url, timeout)
    # 本机回环地址用于离线/测试；生产 HTTPS 默认强制清单签名。
    signature_required = not _is_loopback_url(manifest_url)
    if os.environ.get("OMNIFORM_ALLOW_UNSIGNED_UPDATE") == "1":
        signature_required = False
    try:
        signature_key_id = verify_manifest(data, required=signature_required)
    except UpdateSignatureError as exc:
        raise UpdateError(f"更新清单签名校验失败：{exc}") from exc
    latest = str(data.get("version", "")).strip()
    latest_key = version_key(latest)
    platforms = data.get("platforms")
    if not isinstance(platforms, dict):
        raise UpdateError("更新清单缺少 platforms 对象")
    entry = platforms.get(platform)
    if not isinstance(entry, dict):
        raise UpdateError(
            f"当前平台（{platform}）暂未提供自动更新包，"
            "请到发布页手动下载对应安装包")
    url = str(entry.get("url", "")).strip()
    digest = str(entry.get("sha256", "")).strip().lower()
    if not SHA256_RE.fullmatch(digest):
        raise UpdateError("更新清单的 sha256 必须是 64 位十六进制")
    thumbprint = str(entry.get("signer_thumbprint", "")).strip().upper()
    if thumbprint and not THUMBPRINT_RE.fullmatch(thumbprint):
        raise UpdateError("更新清单的 signer_thumbprint 必须是 40 位十六进制")
    publisher = str(entry.get("publisher", "")).strip()[:512]
    _validate_url(url, "安装包地址")
    try:
        size = int(entry.get("size"))
    except (TypeError, ValueError) as exc:
        raise UpdateError("更新清单的安装包大小必须是整数") from exc
    if size <= 0 or size > MAX_INSTALLER_BYTES:
        raise UpdateError("更新清单的安装包大小超出允许范围")
    assets = _parse_assets(entry, platform)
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
        publisher=publisher,
        signature_key_id=signature_key_id,
        signed=bool(signature_key_id),
        assets=assets,
    )


def _parse_assets(entry: dict, platform: str) -> tuple[UpdateAsset, ...]:
    """解析平台条目里可选的 assets 数组（同平台的多个安装包）。

    清单是签过名的，所以这里的格式错误一律当硬错误：宁可在检查更新时
    报出来，也不要把 sha256 对不上的地址发给用户。
    """
    raw = entry.get("assets")
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise UpdateError(f"更新清单的 {platform}.assets 必须是数组")
    assets: list[UpdateAsset] = []
    names: set[str] = set()
    for item in raw:
        if not isinstance(item, dict):
            raise UpdateError(f"更新清单的 {platform}.assets 每一项都必须是对象")
        name = str(item.get("name", "")).strip()
        if not name:
            raise UpdateError(f"更新清单的 {platform}.assets 项缺少文件名")
        if name in names:
            raise UpdateError(f"更新清单的 {platform}.assets 文件名重复：{name}")
        if Path(name).name != name or name in (".", ".."):
            raise UpdateError(
                f"更新清单的 {platform}.assets 文件名不安全：{name!r}")
        names.add(name)
        url = _validate_url(str(item.get("url", "")).strip(), f"{name} 地址")
        digest = str(item.get("sha256", "")).strip().lower()
        if not SHA256_RE.fullmatch(digest):
            raise UpdateError(f"更新清单的 {name} sha256 必须是 64 位十六进制")
        try:
            size = int(item.get("size"))
        except (TypeError, ValueError) as exc:
            raise UpdateError(f"更新清单的 {name} 大小必须是整数") from exc
        if size <= 0 or size > MAX_INSTALLER_BYTES:
            raise UpdateError(f"更新清单的 {name} 大小超出允许范围")
        assets.append(UpdateAsset(name=name, url=url, sha256=digest, size=size))
    return tuple(assets)


def _safe_name(info: UpdateInfo) -> str:
    if not VERSION_RE.fullmatch(info.latest_version):
        raise UpdateError("版本号不能用于文件名")
    return f"OmniForm-Setup-{info.latest_version}.exe"


def _safe_asset_name(asset: UpdateAsset) -> str:
    """清单里的文件名只允许是纯文件名，防止 `../` 之类写到目录外。"""
    raw = (asset.name or "").strip()
    name = Path(raw).name
    if not raw or name != raw or name in (".", ".."):
        raise UpdateError(f"安装包文件名不安全：{raw!r}")
    return name


def updates_dir(app_dir: Path | None = None) -> Path:
    """升级相关工作目录；默认统一放在可写数据根（BASE_ROOT）下的 `data/updates`。

    1.43.5 及更早的 Windows 安装版把助手状态写到 exe 目录下的 `data/updates`，
    而网页端上传下载用的是可写根的 `data/updates`（exe 的上一级），于是
    「下载的包在 A、回执与回滚在 B」——1.43.5 真机演练里表现为：升级装上了，
    设置页却一直停在 installing，`update_previous` 永远为空。这里统一到
    BASE_ROOT，旧位置只在读取时用 `legacy_updates_dirs()` 兜底。
    """
    if app_dir is None:
        app_dir = BASE_ROOT
    return Path(app_dir) / "data" / "updates"


def legacy_updates_dirs() -> list[Path]:
    """更早版本可能写过的目录，仅用于读取兜底，不再往里写。"""
    if not getattr(sys, "frozen", False):
        return []
    candidates = [Path(sys.executable).resolve().parent]
    if sys.platform.startswith("darwin"):
        candidates.append(BASE_ROOT)
    dirs: list[Path] = []
    for root in candidates:
        path = Path(root) / "data" / "updates"
        if path not in dirs and path != updates_dir():
            dirs.append(path)
    return dirs


def status_path(app_dir: Path | None = None) -> Path:
    """安装助手写结果的位置。"""
    return updates_dir(app_dir) / "status.json"


def ack_path(app_dir: Path | None = None) -> Path:
    """用户点过「知道了」的标记，记的是 status 里的 updated_at。"""
    return updates_dir(app_dir) / "ack.json"


_STATUS_STATES = ("installing", "installed", "failed")
# 本进程启动的 UTC 秒（字典序即时间序）；用来判断状态文件是「上一代进程」写的。
_PROCESS_STARTED_UTC = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())


def _read_status_file(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    state = str(data.get("state", "")).strip()
    if state not in _STATUS_STATES:
        return {}
    try:
        exit_code = int(data.get("exit_code", 0) or 0)
    except (TypeError, ValueError):
        exit_code = 0
    return {
        "state": state,
        "version": str(data.get("version", ""))[:32],
        "message": str(data.get("message", ""))[:500],
        "installer": str(data.get("installer", ""))[:1024],
        "exit_code": exit_code,
        "updated_at": str(data.get("updated_at", ""))[:64],
    }


def _status_candidates(app_dir: Path | None = None) -> list[Path]:
    """先看统一个位置，再兜底更早版本写在 exe 目录下的旧文件。"""
    if app_dir is not None:
        return [Path(app_dir) / "data" / "updates" / "status.json"]
    return [status_path()] + [d / "status.json" for d in legacy_updates_dirs()]


def _write_status_file(status: dict, app_dir: Path | None = None) -> None:
    path = (Path(app_dir) / "data" / "updates" if app_dir is not None
            else updates_dir()) / "status.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".tmp")
    part.write_text(json.dumps(status, ensure_ascii=False), encoding="utf-8")
    part.replace(path)


def _append_update_log(message: str) -> None:
    log = updates_dir().parent / "logs" / "update.log"
    try:
        log.parent.mkdir(parents=True, exist_ok=True)
        line = f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {message}\n"
        with open(log, "a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _heal_installing(status: dict) -> dict:
    """把「新版本已经在跑、状态却停在 installing」的现场补成 installed。

    1.43.5 的真机演练暴露了根因：安装助手 PowerShell 的工作目录就在程序目录里，
    安装器的重启管理器（`CloseApplications=yes`）替换文件前会把它一起关掉，
    于是安装本身成功、新版本正常启动，但助手的后续步骤全丢——
    状态永远是 installing、日志截断在「开始静默安装」、安装包不清理。

    判据要同时成立才补记，避免把「正在安装」误判成「已完成」：
    状态是 installing、记录的目标版本就是当前运行版本、而且这条状态是本进程
    启动之前写的（同一时代进程写的不碰）。
    """
    if status.get("state") != "installing":
        return status
    if status.get("version") != APP_VERSION:
        return status
    stamp = status.get("updated_at") or ""
    if stamp[:19] >= _PROCESS_STARTED_UTC:
        return status
    if not getattr(sys, "frozen", False):
        return status
    healed = dict(status)
    healed["state"] = "installed"
    healed["message"] = (f"已升级到 {APP_VERSION}（新版本启动时补记："
                         "安装助手在替换文件时被安装器关闭）")
    healed["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
    try:
        _write_status_file(healed)
    except OSError:
        return status
    _append_update_log(f"状态自愈：installing -> installed（{APP_VERSION}）")
    try:
        prune_update_installers(APP_VERSION)
    except OSError:
        pass
    return healed


def read_update_status(app_dir: Path | None = None) -> dict:
    """读取助手结果；文件不存在/损坏时返回空字典，不影响设置页加载。"""
    status: dict = {}
    for path in _status_candidates(app_dir):
        status = _read_status_file(path)
        if status:
            break
    if not status:
        return {}
    if app_dir is None:
        status = _heal_installing(status)
    return status


def prune_update_installers(current_version: str = "",
                            dest_dir: Path | None = None,
                            keep: int = 2) -> list[str]:
    """清理 data/updates 里过期的安装包，只留最近的两个版本。

    每版安装包约 150–200 MB，旧逻辑从不删除，装几次就吃掉一个 GB。
    规则：保留最新版本一个、保留「比当前版本旧的最大版本」一个（回滚用），
    其余删除并返回删掉的文件名。
    """
    root = Path(dest_dir) if dest_dir is not None else updates_dir()
    if not root.is_dir():
        return []
    patterns = (
        re.compile(r"OmniForm-Setup-(\d+(?:\.\d+){0,3})\.exe"),
        re.compile(r"OmniForm-(\d+(?:\.\d+){0,3})-macos[\w.-]*\.zip"),
        re.compile(r"OmniForm-(\d+(?:\.\d+){0,3})-linux[\w.-]*\.(?:AppImage|tar\.gz|deb)"),
    )
    found: list[tuple[tuple[int, int, int, int], Path]] = []
    for regex in patterns:
        for path in root.glob("OmniForm-*"):
            if not path.is_file() or path.suffix == ".part":
                continue
            match = regex.fullmatch(path.name)
            if not match:
                continue
            try:
                found.append((version_key(match.group(1)), path))
            except UpdateError:
                continue
    if len(found) <= keep:
        return []
    try:
        current_key = version_key(current_version) if current_version else None
    except UpdateError:
        current_key = None
    keep_paths: set[Path] = set()
    ordered = sorted(found, key=lambda item: (item[0], item[1].stat().st_mtime))
    if ordered:
        keep_paths.add(ordered[-1][1])
    older = [item for item in ordered[:-1]
             if current_key is None or item[0] < current_key]
    if older:
        keep_paths.add(older[-1][1])
    removed: list[str] = []
    for _, path in ordered:
        if path in keep_paths:
            continue
        try:
            path.unlink()
            removed.append(path.name)
        except OSError:
            continue
    if removed:
        _append_update_log("清理旧安装包：" + "、".join(removed))
    return removed


def _read_ack(app_dir: Path | None = None) -> str:
    path = ack_path(app_dir)
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return ""
    if isinstance(data, dict):
        return str(data.get("updated_at", ""))[:64]
    return ""


def read_update_receipt(app_dir: Path | None = None) -> dict:
    """升级助手留下的结果，只在用户还没确认过时返回。

    `installing` 不算回执（同一次升级的中间态），ack 记录的 updated_at 与
    status 里的相同就说明已经看过，返回空字典让前端把 banner 收起来。
    额外给 `log` / `installer` 两个绝对路径，供失败时让用户自己去看。
    """
    status = read_update_status(app_dir)
    if status.get("state") not in ("installed", "failed"):
        return {}
    stamp = status.get("updated_at") or ""
    if stamp and _read_ack(app_dir) == stamp:
        return {}
    receipt = dict(status)
    receipt["log"] = str(updates_dir(app_dir).parent / "logs" / "update.log")
    return receipt


def acknowledge_update_receipt(stamp: str,
                               app_dir: Path | None = None) -> dict:
    """标记某次升级结果已读；stamp 必须与当前 status.updated_at 一致。"""
    stamp = (stamp or "").strip()[:64]
    status = read_update_status(app_dir)
    current = status.get("updated_at") or ""
    if not stamp:
        raise UpdateError("缺少 updated_at")
    if current and stamp != current:
        raise UpdateError("该升级结果已过期，请刷新页面")
    path = ack_path(app_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".tmp")
    part.write_text(json.dumps({"updated_at": current or stamp},
                               ensure_ascii=False), encoding="utf-8")
    part.replace(path)
    return {"updated_at": current or stamp}


def planned_download(info: UpdateInfo, name: str = "") -> tuple[str, int]:
    """下载前预测「文件名 + 总字节」，不发起网络。

    进度接口只读文件系统，所以必须提前知道目标文件名和清单声明的大小；
    这里的规则必须和 download_update / download_asset 完全一致，统一放一处。
    """
    if name:
        # 单包清单（没有 assets）时前端根本选不到「其它包」，按主包处理即可。
        if not info.assets:
            return _safe_name(info), int(info.size or 0)
        asset = find_asset(info, name)
        return _safe_asset_name(asset), int(asset.size or 0)
    if info.assets:
        first = info.assets[0]
        return _safe_asset_name(first), int(first.size or 0)
    return _safe_name(info), int(info.size or 0)


def download_update(info: UpdateInfo, dest_dir: Path,
                    timeout: float = 60.0, progress=None) -> Path:
    """下载并校验安装包（清单里的主下载）。

    1.42.0 起清单可以给同一平台多个包，主下载就是 assets[0]；旧清单没有
    assets，就回落到按版本号命名的 Windows 安装包名。文件名一律取自清单，
    不再假设扩展名是 .exe —— Linux 的主下载是 AppImage。
    """
    if not info.available:
        raise UpdateError("当前已是最新版本，无需下载")
    if info.assets:
        return download_asset(info.assets[0], dest_dir, timeout, progress)
    return _download_to(info.url, info.size, info.sha256,
                        _safe_name(info), dest_dir, timeout, progress)


def download_asset(asset: UpdateAsset, dest_dir: Path,
                   timeout: float = 60.0, progress=None) -> Path:
    """下载清单里指定的某个包，包括非主下载的 deb / tar.gz。"""
    return _download_to(asset.url, asset.size, asset.sha256,
                        _safe_asset_name(asset), dest_dir, timeout, progress)


def find_asset(info: UpdateInfo, name: str) -> UpdateAsset:
    """按文件名找同平台的包；找不到时把可选名字列进错误里。"""
    wanted = (name or "").strip()
    for asset in info.assets:
        if asset.name == wanted:
            return asset
    known = "、".join(a.name for a in info.assets) or "（清单未列出其它包）"
    raise UpdateError(f"清单里没有安装包 {wanted!r}；可选：{known}")


def _download_to(url: str, size: int, sha256: str, filename: str,
                 dest_dir: Path, timeout: float = 60.0,
                 progress=None) -> Path:
    """下载并校验单个文件；支持 .part 断点续传。

    网络中断时保留 .part，下一次调用从已有字节继续；只有大小或 SHA-256
    校验失败才删除断点，避免把损坏文件当成可续传的起点。
    """
    _validate_url(url, "安装包地址")
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / filename
    if final.is_file() and final.stat().st_size == size:
        if _sha256(final) == sha256:
            return final
        final.unlink()
    part = dest_dir / (final.name + ".part")

    offset = 0
    digest = hashlib.sha256()
    if part.is_file():
        existing = part.stat().st_size
        if existing == size:
            if _sha256(part) == sha256:
                os.replace(part, final)
                return final
            part.unlink()
        elif 0 < existing < size:
            offset = existing
            with open(part, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
        else:
            part.unlink()

    headers = {"User-Agent": "OmniForm-Updater/1.0",
               "Accept": "application/octet-stream"}
    if offset:
        headers["Range"] = f"bytes={offset}-"
    total = offset
    try:
        with _open_update_stream(url, headers, timeout) as resp:
            _validate_url(resp.geturl(), "安装包最终地址")
            status = int(getattr(resp, "status", 200) or 200)
            if offset and status != 206:
                # 服务器不支持 Range，只能从零开始。
                offset = 0
                total = 0
                digest = hashlib.sha256()
                part.unlink(missing_ok=True)
            if progress and offset:
                progress(offset, size)
            with open(part, "ab" if offset else "wb") as fh:
                while True:
                    chunk = resp.read(1 << 20)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > size or total > MAX_INSTALLER_BYTES:
                        raise UpdateError("安装包实际大小超过清单声明")
                    digest.update(chunk)
                    fh.write(chunk)
                    if progress:
                        progress(total, size)
        if total < size:
            raise IncompleteDownload(
                f"下载不完整（{total}/{size} 字节），已保留断点，可重试")
        if total > size:
            raise UpdateError(f"安装包大小不符：期望 {size}，实际 {total}")
        if digest.hexdigest() != sha256:
            raise UpdateError("安装包 SHA-256 校验失败，已删除")
        os.replace(part, final)
        return final
    except IncompleteDownload:
        raise
    except UpdateError:
        part.unlink(missing_ok=True)
        raise
    except urllib.error.HTTPError as exc:
        if exc.code == 416 and offset:
            part.unlink(missing_ok=True)
            raise UpdateError(
                "服务器拒绝断点续传（416），已删除断点，请重新下载") from exc
        raise UpdateError(f"下载安装包失败：HTTP {exc.code}") from exc
    except Exception as exc:
        # 网络中断：保留 .part，用户下次点下载即可续传。
        raise UpdateError(
            f"下载中断，已保留断点（{total} 字节），可重试：{exc}") from exc


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sha256_file(path: Path) -> str:
    """对外暴露文件哈希，供安装/回滚前二次校验。"""
    return _sha256(Path(path))


def make_manifest(version: str, installer: Path, base_url: str,
                  notes: str = "", platform: str = "windows-x64",
                  signer_thumbprint: str = "", publisher: str = "",
                  signing_key: str | Path | None = None,
                  signing_password: bytes | None = None) -> dict:
    """构建发布清单；base_url 是安装包所在目录的公开前缀。

    signing_key 为空时生成未签名清单，只适用于回环测试或本地演练；
    正式发布应传入 Ed25519 私钥（或设置 OMNIFORM_UPDATE_SIGNING_KEY）。
    """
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
    publisher = (publisher or "").strip()
    if len(publisher) > 512:
        raise UpdateError("发布者主体不能超过 512 个字符")
    entry = {
        "url": base_url + installer.name,
        "sha256": _sha256(installer),
        "size": installer.stat().st_size,
    }
    if thumbprint:
        entry["signer_thumbprint"] = thumbprint
    if publisher:
        entry["publisher"] = publisher
    manifest = {
        "version": version,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notes": notes,
        "platforms": {platform: entry},
    }
    if signing_key:
        from infrastructure.update_signing import sign_manifest
        try:
            manifest = sign_manifest(manifest, signing_key,
                                     password=signing_password)
        except UpdateSignatureError as exc:
            raise UpdateError(f"更新清单签名失败：{exc}") from exc
    return manifest


def build_manifest(version: str, base_url: str,
                   platform_files: Mapping[str, Sequence[Path]],
                   notes: str = "", signer_thumbprint: str = "",
                   publisher: str = "",
                   signing_key: str | Path | None = None,
                   signing_password: bytes | None = None) -> dict:
    """一次写入多个平台的清单；每个平台第一个文件是该平台的主下载。

    平台键由 `platform_key()` 的规则给出（windows-x64 / linux-x64 ……）。
    主下载字段 `url / sha256 / size` 是指向第一个文件的兼容层：只认这三个
    字段的旧客户端仍然能更新；`assets` 列出该平台的全部包，顺序与传入一致，
    由新客户端和发布页决定怎么展示。

    顺序因此不是随手排的：Windows 放 exe，Linux 放 AppImage（三件里最接近
    「拿到就能跑」的那个），deb 与 tar.gz 跟在后面。
    """
    version_key(version)
    if not platform_files:
        raise UpdateError("清单至少要有一个平台")
    if not base_url.endswith("/"):
        base_url += "/"
    _validate_url(base_url, "发布地址")
    thumbprint = (signer_thumbprint or "").strip().upper()
    if thumbprint and not THUMBPRINT_RE.fullmatch(thumbprint):
        raise UpdateError("签名证书指纹必须是 40 位十六进制")
    publisher = (publisher or "").strip()
    if len(publisher) > 512:
        raise UpdateError("发布者主体不能超过 512 个字符")

    platforms: dict[str, dict] = {}
    for name, files in platform_files.items():
        paths = [Path(p) for p in files]
        if not paths:
            raise UpdateError(f"平台 {name} 没有给出安装包")
        assets = []
        for path in paths:
            if not path.is_file() or path.stat().st_size <= 0:
                raise UpdateError(f"安装包不存在或为空：{path}")
            assets.append({
                "name": path.name,
                "url": base_url + path.name,
                "sha256": _sha256(path),
                "size": path.stat().st_size,
            })
        main = assets[0]
        entry = {
            "url": main["url"],
            "sha256": main["sha256"],
            "size": main["size"],
            "assets": assets,
        }
        if thumbprint:
            entry["signer_thumbprint"] = thumbprint
        if publisher:
            entry["publisher"] = publisher
        platforms[name] = entry

    manifest = {
        "version": version,
        "published_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "notes": notes,
        "platforms": platforms,
    }
    if signing_key:
        from infrastructure.update_signing import sign_manifest
        try:
            manifest = sign_manifest(manifest, signing_key,
                                     password=signing_password)
        except UpdateSignatureError as exc:
            raise UpdateError(f"更新清单签名失败：{exc}") from exc
    return manifest


def app_bundle_path(executable: Path | None = None) -> Path | None:
    """从 `.app/Contents/MacOS/OmniForm` 回到 `OmniForm.app`；不在包里时返回 None。"""
    exe = Path(executable or sys.executable).resolve()
    parts = exe.parts
    for index in range(len(parts) - 1, -1, -1):
        if parts[index].endswith(".app"):
            return Path(*parts[: index + 1])
    return None


def appimage_path(executable: Path | None = None) -> Path | None:
    """当前进程如果是 AppImage 跑起来的，返回那个 `.AppImage` 文件本身。

    AppImage 运行时会把镜像挂到 `/tmp/.mount_XXXXXX`，`sys.executable`
    指向挂载点里的二进制，跟"要替换的那个文件"完全不是一回事；镜像的
    真实路径只由 AppImage runtime 写在环境变量 `APPIMAGE` 里。

    `--appimage-extract-and-run` 会先解包再执行，这种情况没有可替换的镜像，
    返回 None 让调用方明确报错，而不是去猜一个可能误删的路径。
    """
    raw = (os.environ.get("APPIMAGE") or "").strip()
    if raw:
        candidate = Path(raw)
        try:
            if candidate.is_file():
                return candidate.resolve()
        except OSError:
            pass
    exe = Path(executable or sys.executable)
    if exe.name.lower().endswith(".appimage"):
        try:
            return exe.resolve()
        except OSError:
            return exe
    return None


def is_installed_build(executable: Path | None = None,
                       frozen: bool | None = None) -> bool:
    """只有安装版才能自动替换自身；便携版/源码运行一律不允许。

    Windows 认 `unins000.exe`（Inno Setup 的卸载器）；macOS 认「可执行文件在
    `.app/Contents/MacOS` 里」，dmg 拖进「应用程序」后就是这个结构；
    Linux 认「由 AppImage runtime 启动」——deb 装到 `/opt` 要 root 才能动，
    不在自动升级的范围里。
    """
    if frozen is None:
        frozen = bool(getattr(sys, "frozen", False))
    if not frozen:
        return False
    exe = Path(executable or sys.executable)
    # 先判平台再看 os.name：两者顺序颠倒时，任何「模拟另一个平台」的调用
    # （测试、CI 里的跨平台自检）都会先落进 Windows 分支。
    if sys.platform == "darwin":
        return app_bundle_path(exe) is not None
    if sys.platform.startswith("linux"):
        return appimage_path(exe) is not None
    if os.name == "nt":
        return (exe.parent / "unins000.exe").is_file()
    return False


def version_from_installer_name(path: Path) -> str:
    """从包名里取版本，回滚时显示用。

    覆盖 `OmniForm-Setup-1.43.4.exe`、`OmniForm-1.43.4-macos-arm64.zip`
    `OmniForm-1.43.4-linux-x86_64.AppImage` 等命名。
    """
    match = re.search(r"(\d+(?:\.\d+){0,3})", Path(path).name)
    return match.group(1) if match else ""


def find_previous_installer(dest_dir: Path, current_version: str) -> Path | None:
    """在 data/updates 里找比当前版本旧的安装包，供手动回滚。"""
    current_key = version_key(current_version)
    patterns = (
        re.compile(r"OmniForm-Setup-(\d+(?:\.\d+){0,3})\.exe"),
        re.compile(r"OmniForm-(\d+(?:\.\d+){0,3})-macos[\w.-]*\.zip"),
        # AppImage 也能自替换，回滚清单里自然要算上它
        re.compile(r"OmniForm-(\d+(?:\.\d+){0,3})-linux[\w.-]*\.AppImage"),
    )
    candidates: list[tuple[tuple[int, int, int, int], Path]] = []
    for regex in patterns:
        for path in Path(dest_dir).glob("OmniForm-*"):
            match = regex.fullmatch(path.name)
            if not match or not path.is_file() or path.stat().st_size <= 0:
                continue
            try:
                key = version_key(match.group(1))
            except UpdateError:
                continue
            if key < current_key:
                candidates.append((key, path))
    if not candidates:
        return None
    candidates.sort(key=lambda item: item[0], reverse=True)
    return candidates[0][1]


def _ps_quote(value: str) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def spawn_update_helper(installer: Path, app_exe: Path,
                        app_args: list[str], parent_pid: int,
                        version: str = "", expected_sha256: str = "") -> Path:
    """启动脱离当前进程的 PowerShell 助手：等本进程退出→静默安装→重启。

    助手把过程写入 <app>/data/logs/update.log，把结果写入
    <app>/data/updates/status.json；失败时保留日志和安装包，便于回滚。
    expected_sha256 非空时，助手会在安装前再次校验，并复制到随机临时文件，
    防止校验后安装包被替换（未签名通道尤其需要）。
    """
    installer = Path(installer).resolve()
    app_exe = Path(app_exe).resolve()
    if not installer.is_file():
        raise UpdateError(f"安装包不存在：{installer}")
    if not app_exe.is_file():
        raise UpdateError(f"程序不存在：{app_exe}")
    expected_sha256 = (expected_sha256 or "").strip().lower()
    if expected_sha256 and not SHA256_RE.fullmatch(expected_sha256):
        raise UpdateError("安装包 SHA-256 必须是 64 位十六进制")
    if sys.platform == "darwin":
        return _spawn_macos_helper(installer, app_exe, app_args, parent_pid,
                                   version, expected_sha256)
    if sys.platform.startswith("linux"):
        return _spawn_linux_helper(installer, app_exe, app_args, parent_pid,
                                   version, expected_sha256)
    if os.name != "nt":
        raise UpdateError("自动安装支持 Windows 安装版、macOS 应用包与 Linux AppImage")

    # 参数要拼成 PowerShell 字面量，不能写成 @('...' | ConvertFrom-Json)：
    # PowerShell 5.1 里 `[string[]]$x = @('[]' | ConvertFrom-Json)` 得到的是
    # 「含一个空字符串」的数组（Count=1、[bool] 为 False），于是
    # `Start-Process -ArgumentList $x` 立刻抛
    # 「Cannot validate argument on parameter 'ArgumentList'」——
    # 安装明明成功（安装器 exit=0），新版本却不会启动，状态还被记成 failed。
    # 空列表必须落成真正的 `@()`；顺带丢掉空白参数，空参数对启动没有意义。
    app_args = [str(a) for a in app_args if str(a).strip()]
    args_literal = "@(" + ", ".join(_ps_quote(a) for a in app_args) + ")"
    script = "\n".join([
        "$ErrorActionPreference = 'Stop'",
        "$ProgressPreference = 'SilentlyContinue'",
        f"$parentPid = {int(parent_pid)}",
        f"$installer = {_ps_quote(str(installer))}",
        f"$app = {_ps_quote(str(app_exe))}",
        f"$version = {_ps_quote(version)}",
        f"$expectedSha256 = {_ps_quote(expected_sha256)}",
        f"[string[]]$appArgs = {args_literal}",
        "$runInstaller = $installer",
        "$tempInstaller = ''",
        "$appDir = Split-Path -Parent $app",
        f"$base = {_ps_quote(str(BASE_ROOT))}",
        "$updateDir = Join-Path $base 'data\\updates'",
        "$logDir = Join-Path $base 'data\\logs'",
        "New-Item -ItemType Directory -Force -Path $updateDir | Out-Null",
        "New-Item -ItemType Directory -Force -Path $logDir | Out-Null",
        "$log = Join-Path $logDir 'update.log'",
        "$statusPath = Join-Path $updateDir 'status.json'",
        "function Write-Log([string]$message) {",
        "  $line = '{0} {1}' -f (Get-Date).ToUniversalTime().ToString('o'), $message",
        "  Add-Content -LiteralPath $log -Value $line -Encoding UTF8",
        "}",
        "function Write-Status([string]$state, [string]$message, [int]$code) {",
        "  $payload = [ordered]@{",
        "    state = $state; version = $version; message = $message;",
        "    installer = $installer; exit_code = $code;",
        "    updated_at = (Get-Date).ToUniversalTime().ToString('o')",
        "  }",
        "  $payload | ConvertTo-Json -Compress | Set-Content -LiteralPath $statusPath -Encoding UTF8",
        "}",
        "function Get-Sha256([string]$path) {",
        "  (Get-FileHash -LiteralPath $path -Algorithm SHA256).Hash.ToLowerInvariant()",
        "}",
        "try {",
        "  Write-Status 'installing' '安装器已启动，等待旧进程退出' 0",
        "  while (Get-Process -Id $parentPid -ErrorAction SilentlyContinue) {",
        "    Start-Sleep -Milliseconds 500",
        "  }",
        "  Write-Log '旧进程已退出，开始静默安装'",
        "  if ($expectedSha256 -ne '') {",
        "    $actual = Get-Sha256 $installer",
        "    if ($actual -ne $expectedSha256) {",
        "      Write-Status 'failed' ('安装包哈希不符：' + $actual) 1",
        "      exit 1",
        "    }",
        "    $tempInstaller = Join-Path ([IO.Path]::GetTempPath()) ('omniform-setup-' + [guid]::NewGuid().ToString('N') + '.exe')",
        "    Copy-Item -LiteralPath $installer -Destination $tempInstaller -Force",
        "    if ((Get-Sha256 $tempInstaller) -ne $expectedSha256) {",
        "      Write-Status 'failed' '安装包复制后哈希不符' 1",
        "      exit 1",
        "    }",
        "    $runInstaller = $tempInstaller",
        "  }",
        "  $proc = Start-Process -FilePath $runInstaller -PassThru -ArgumentList @(",
        "    '/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART',",
        "    '/CURRENTUSER', '/SP-', '/CLOSEAPPLICATIONS'",
        "  )",
        "  Write-Log ('installer launched pid=' + $proc.Id)",
        "  if (-not $proc.WaitForExit(300000)) {",
        "    Write-Status 'failed' '安装器超过 300 秒仍未退出' 1",
        "    exit 1",
        "  }",
        "  Write-Log ('installer exit=' + $proc.ExitCode)",
        "  if ($proc.ExitCode -ne 0) {",
        "    Write-Status 'failed' ('安装器退出码 ' + $proc.ExitCode) $proc.ExitCode",
        "    exit $proc.ExitCode",
        "  }",
        "  if (-not (Test-Path -LiteralPath $app)) {",
        "    Write-Status 'failed' '安装后找不到主程序' 1",
        "    exit 1",
        "  }",
        "  Start-Sleep -Milliseconds 800",
        "  if ($null -ne $appArgs -and $appArgs.Count -gt 0) {",
        "    $started = Start-Process -FilePath $app -ArgumentList $appArgs -WorkingDirectory $appDir -PassThru",
        "  } else {",
        "    $started = Start-Process -FilePath $app -WorkingDirectory $appDir -PassThru",
        "  }",
        "  Write-Log ('new process id=' + $started.Id)",
        "  Start-Sleep -Seconds 8",
        "  if ($started.HasExited) {",
        "    $code = $started.ExitCode",
        "    Write-Status 'failed' ('新版本启动后立即退出，退出码 ' + $code) $code",
        "    exit 1",
        "  }",
        "  Write-Status 'installed' '安装完成，新版本已稳定启动' 0",
        "} catch {",
        "  $message = $_.Exception.Message",
        "  Write-Log ('ERROR: ' + $message)",
        "  Write-Status 'failed' $message 1",
        "  exit 1",
        "} finally {",
        "  Remove-Item -LiteralPath $PSCommandPath -Force -ErrorAction SilentlyContinue",
        "  if ($tempInstaller) {",
        "    Remove-Item -LiteralPath $tempInstaller -Force -ErrorAction SilentlyContinue",
        "  }",
        "}",
        "",
    ])
    path = Path(tempfile.gettempdir()) / f"omniform-update-{uuid.uuid4().hex}.ps1"
    path.write_text(script, encoding="utf-8-sig")

    powershell = shutil.which("powershell.exe")
    if not powershell:
        raise UpdateError("找不到 Windows PowerShell，无法启动安装助手")
    log_dir = updates_dir().parent / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    startupinfo = None
    if os.name == "nt":
        startupinfo = subprocess.STARTUPINFO()
        startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startupinfo.wShowWindow = subprocess.SW_HIDE
    # 不要用 DETACHED_PROCESS/CREATE_NO_WINDOW：Windows PowerShell 5.1 在
    # 没有控制台时会直接以 0xFFFD0000 退出，助手永远不会执行。保留
    # -WindowStyle Hidden，并给它有效的标准句柄，父进程退出后它能独立跑完。
    # 工作目录必须是临时目录：放在程序目录里会让安装器的重启管理器把它
    # 当成「占用待替换目录的进程」一并关掉（1.43.5 真机演练实测），
    # 于是助手写完第一行日志就消失，状态永远停在 installing。
    with open(log_dir / "update-host.log", "ab") as host_log:
        subprocess.Popen(
            [powershell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-WindowStyle", "Hidden", "-File", str(path)],
            cwd=tempfile.gettempdir(),
            stdin=subprocess.DEVNULL,
            stdout=host_log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            startupinfo=startupinfo,
            env=powershell_env(),
        )
    return path


def _sh_quote(value: str) -> str:
    return "'" + str(value).replace("'", "'\\''") + "'"


def _spawn_macos_helper(installer: Path, app_exe: Path, app_args: list[str],
                        parent_pid: int, version: str,
                        expected_sha256: str) -> Path:
    """macOS 升级助手：等旧进程退出→解压 zip→整包替换 `.app`→重新打开。

    为什么不用 dmg：dmg 要先挂载、拷贝、卸载，任何一步失败都会留下挂载点；
    zip 用 `ditto -x -k` 直接解出 `.app`，替换是「先复制到同目录的暂存名、
    再把旧的改名、最后把暂存名改成正式名」，任一步失败都能把旧包改回来。

    为什么写 bash 而不是复用 PowerShell：macOS 上没有 PowerShell，
    这个脚本只依赖系统自带的 `ditto`、`shasum`、`xattr`、`open`、`pgrep`。
    """
    bundle = app_bundle_path(app_exe)
    if bundle is None:
        raise UpdateError(f"当前程序不在 .app 包里，无法自动升级：{app_exe}")
    work_root = updates_dir().parent.parent
    log_dir = work_root / "data" / "logs"
    status = status_path()
    log_dir.mkdir(parents=True, exist_ok=True)
    status.parent.mkdir(parents=True, exist_ok=True)

    args_array = " ".join(_sh_quote(a) for a in app_args if str(a).strip())
    if args_array:
        args_line = f"ARGS=({args_array})"
    else:
        args_line = "ARGS=()"

    script = "\n".join([
        "#!/bin/bash",
        "# 万象 OmniForm macOS 升级助手（由主程序生成，运行一次后自删）",
        "set -u",
        f"PARENT_PID={int(parent_pid)}",
        f"ZIP={_sh_quote(str(installer))}",
        f"APP={_sh_quote(str(bundle))}",
        f"EXE={_sh_quote(str(app_exe))}",
        f"VERSION={_sh_quote(version)}",
        f"EXPECTED={_sh_quote(expected_sha256)}",
        f"STATUS={_sh_quote(str(status))}",
        f"LOG={_sh_quote(str(log_dir / 'update.log'))}",
        args_line,
        "",
        "log() { printf '%s %s\\n' \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" \"$1\" >> \"$LOG\"; }",
        "write_status() {",
        "  printf '{\"state\":\"%s\",\"version\":\"%s\",\"message\":\"%s\","
        "\"installer\":\"%s\",\"exit_code\":%s,\"updated_at\":\"%s\"}\\n' \\",
        "    \"$1\" \"$VERSION\" \"$2\" \"$ZIP\" \"$3\" "
        "\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" > \"$STATUS\"",
        "}",
        "fail() {",
        "  log \"ERROR: $1\"",
        "  write_status failed \"$1\" 1",
        "  open -R \"$ZIP\" >/dev/null 2>&1 || true",
        "  exit 1",
        "}",
        "",
        "write_status installing '安装助手已启动，等待旧进程退出' 0",
        "while kill -0 \"$PARENT_PID\" 2>/dev/null; do sleep 0.5; done",
        "log '旧进程已退出，开始解压新版本'",
        "",
        "if [ -n \"$EXPECTED\" ]; then",
        "  ACTUAL=$(shasum -a 256 \"$ZIP\" | awk '{print $1}' | tr 'A-Z' 'a-z')",
        "  [ \"$ACTUAL\" = \"$EXPECTED\" ] || fail \"安装包哈希不符：$ACTUAL\"",
        "fi",
        "",
        "WORK=$(mktemp -d \"${TMPDIR:-/tmp}/omniform-update.XXXXXX\") || fail '无法创建临时目录'",
        "ditto -x -k \"$ZIP\" \"$WORK\" || { rm -rf \"$WORK\"; fail '解压安装包失败'; }",
        "NEW=$(find \"$WORK\" -maxdepth 3 -name '*.app' -type d | head -n 1)",
        "[ -n \"$NEW\" ] || { rm -rf \"$WORK\"; fail '压缩包里没有 .app'; }",
        "log \"解出 $NEW\"",
        "",
        "BUNDLED=$(\"$NEW/Contents/MacOS/$(basename \"$EXE\")\" --version 2>/dev/null | tr -d '[:space:]')",
        "if [ -n \"$VERSION\" ] && [ -n \"$BUNDLED\" ] && [ \"$BUNDLED\" != \"$VERSION\" ]; then",
        "  rm -rf \"$WORK\"",
        "  fail \"新包版本是 $BUNDLED，与清单声明的 $VERSION 不符\"",
        "fi",
        "xattr -dr com.apple.quarantine \"$NEW\" >/dev/null 2>&1 || true",
        "",
        "STAGE=\"$APP.omniform-new\"",
        "BACKUP=\"$APP.omniform-old\"",
        "rm -rf \"$STAGE\" \"$BACKUP\"",
        "ditto \"$NEW\" \"$STAGE\" || { rm -rf \"$WORK\" \"$STAGE\"; "
        "fail '无法写入应用目录（把 OmniForm 拖到「应用程序」后再试，或手动安装）'; }",
        "if [ -e \"$APP\" ]; then",
        "  mv \"$APP\" \"$BACKUP\" || { rm -rf \"$WORK\" \"$STAGE\"; fail '无法移走旧版本'; }",
        "fi",
        "if ! mv \"$STAGE\" \"$APP\"; then",
        "  [ -e \"$BACKUP\" ] && mv \"$BACKUP\" \"$APP\"",
        "  rm -rf \"$WORK\" \"$STAGE\"",
        "  fail '替换应用包失败，已回滚到旧版本'",
        "fi",
        "xattr -dr com.apple.quarantine \"$APP\" >/dev/null 2>&1 || true",
        "log '应用包已替换，准备重启'",
        "",
        "if [ ${#ARGS[@]} -gt 0 ]; then",
        "  open -n \"$APP\" --args \"${ARGS[@]}\" || fail '无法启动新版本'",
        "else",
        "  open -n \"$APP\" || fail '无法启动新版本'",
        "fi",
        "sleep 8",
        "if pgrep -f \"$APP/Contents/MacOS/\" >/dev/null 2>&1; then",
        "  rm -rf \"$WORK\" \"$BACKUP\"",
        "  log '新版本已启动'",
        "  write_status installed '升级完成，新版本已稳定启动' 0",
        "else",
        "  if [ -e \"$BACKUP\" ]; then",
        "    rm -rf \"$APP\"",
        "    mv \"$BACKUP\" \"$APP\"",
        "    open -n \"$APP\" >/dev/null 2>&1 || true",
        "  fi",
        "  rm -rf \"$WORK\"",
        "  fail '新版本启动后立即退出，已回滚到旧版本'",
        "fi",
        "rm -f \"$0\"",
        "",
    ])

    path = Path(tempfile.gettempdir()) / f"omniform-update-{uuid.uuid4().hex}.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    with open(log_dir / "update-host.log", "ab") as host_log:
        subprocess.Popen(
            ["/bin/bash", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=host_log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            start_new_session=True,
        )
    return path


def _spawn_linux_helper(installer: Path, app_exe: Path, app_args: list[str],
                        parent_pid: int, version: str,
                        expected_sha256: str) -> Path:
    """Linux 升级助手：等旧进程退出→校验→同目录暂存→替换 AppImage→重启。

    三条硬约束决定了这个脚本的形状：

    1. **不能原地覆盖**：运行中的 AppImage 把 squashfs 挂在
       `/tmp/.mount_XXXXXX` 上，父进程没退出时写镜像会 EBUSY。所以先
       `kill -0` 等父进程消失，再等 `mountpoint` 报挂载点已卸载。
    2. **暂存必须同目录**：`mv` 只有在同一文件系统内才是原子的，跨盘复制会
       留下「半个 AppImage」这种既跑不了也回不去的中间态；`/tmp` 还常常是
       `noexec`，放那儿连自检都跑不起来。
    3. **必须能回滚**：旧镜像先改名成 `.omniform-old` 保留，新镜像替换失败、
       或者启动后立刻退出，都把旧名字改回来，用户至少还在能用的版本上。

    与 macOS 助手一样只依赖系统自带工具：`sha256sum` / `mountpoint` / `nohup`。
    """
    target = appimage_path(app_exe)
    if target is None:
        raise UpdateError(
            "当前不是 AppImage 运行（可能用了 --appimage-extract-and-run），"
            "没有可替换的镜像文件；请手动下载新版本替换")
    parent_dir = target.parent
    if not os.access(parent_dir, os.W_OK):
        raise UpdateError(
            f"AppImage 所在目录不可写：{parent_dir}；把它移到自己的目录"
            "（例如 ~/Applications）后再升级，或手动替换")
    work_root = updates_dir().parent.parent
    log_dir = work_root / "data" / "logs"
    status = status_path()
    log_dir.mkdir(parents=True, exist_ok=True)
    status.parent.mkdir(parents=True, exist_ok=True)

    args_array = " ".join(_sh_quote(a) for a in app_args if str(a).strip())
    if args_array:
        args_line = f"ARGS=({args_array})"
    else:
        args_line = "ARGS=()"
    appdir = (os.environ.get("APPDIR") or "").strip()

    script = "\n".join([
        "#!/bin/bash",
        "# 万象 OmniForm Linux（AppImage）升级助手（由主程序生成，运行一次后自删）",
        "set -u",
        f"PARENT_PID={int(parent_pid)}",
        f"ZIP={_sh_quote(str(installer))}",
        f"TARGET={_sh_quote(str(target))}",
        f"APPDIR={_sh_quote(appdir)}",
        f"VERSION={_sh_quote(version)}",
        f"EXPECTED={_sh_quote(expected_sha256)}",
        f"STATUS={_sh_quote(str(status))}",
        f"LOG={_sh_quote(str(log_dir / 'update.log'))}",
        args_line,
        "",
        "NEW=\"$TARGET.omniform-new\"",
        "BACKUP=\"$TARGET.omniform-old\"",
        "log() { printf '%s %s\\n' \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" \"$1\" >> \"$LOG\"; }",
        "write_status() {",
        "  printf '{\"state\":\"%s\",\"version\":\"%s\",\"message\":\"%s\","
        "\"installer\":\"%s\",\"exit_code\":%s,\"updated_at\":\"%s\"}\\n' \\",
        "    \"$1\" \"$VERSION\" \"$2\" \"$ZIP\" \"$3\" "
        "\"$(date -u +%Y-%m-%dT%H:%M:%SZ)\" > \"$STATUS\"",
        "}",
        "fail() {",
        "  log \"ERROR: $1\"",
        "  write_status failed \"$1\" 1",
        "  exit 1",
        "}",
        "",
        "write_status installing '安装助手已启动，等待旧进程退出' 0",
        "while kill -0 \"$PARENT_PID\" 2>/dev/null; do sleep 0.5; done",
        "",
        "# 父进程消失不等于镜像已卸载，AppRun 的退出钩子可能还在收尾",
        "if [ -n \"$APPDIR\" ]; then",
        "  for _ in $(seq 1 40); do",
        "    mountpoint -q \"$APPDIR\" 2>/dev/null || break",
        "    sleep 0.5",
        "  done",
        "fi",
        "",
        "if [ -n \"$EXPECTED\" ]; then",
        "  ACTUAL=$(sha256sum \"$ZIP\" | awk '{print $1}' | tr 'A-Z' 'a-z')",
        "  [ \"$ACTUAL\" = \"$EXPECTED\" ] || fail \"安装包哈希不符：$ACTUAL\"",
        "fi",
        "",
        "rm -f \"$NEW\"",
        "cp -- \"$ZIP\" \"$NEW\" || fail '无法复制新版本（磁盘空间不足或目录只读）'",
        "chmod 755 \"$NEW\"",
        "",
        "# 让新镜像自己报版本：下错平台、下到旧包都能在这里拦住",
        "BUNDLED=$(APPIMAGE=\"$NEW\" \"$NEW\" --version 2>/dev/null | tr -d '[:space:]')",
        "if [ -n \"$VERSION\" ] && [ -n \"$BUNDLED\" ] && [ \"$BUNDLED\" != \"$VERSION\" ]; then",
        "  rm -f \"$NEW\"",
        "  fail \"新包版本是 $BUNDLED，与清单声明的 $VERSION 不符\"",
        "fi",
        "log \"新版本已就位：${BUNDLED:-未取到版本}\"",
        "",
        "rm -f \"$BACKUP\"",
        "mv -f \"$TARGET\" \"$BACKUP\" || { rm -f \"$NEW\"; fail '无法移走旧版本'; }",
        "if ! mv -f \"$NEW\" \"$TARGET\"; then",
        "  mv -f \"$BACKUP\" \"$TARGET\"",
        "  rm -f \"$NEW\"",
        "  fail '替换 AppImage 失败，已回滚到旧版本'",
        "fi",
        "chmod 755 \"$TARGET\"",
        "log 'AppImage 已替换，准备重启'",
        "",
        "if [ ${#ARGS[@]} -gt 0 ]; then",
        "  nohup \"$TARGET\" \"${ARGS[@]}\" >/dev/null 2>&1 &",
        "else",
        "  nohup \"$TARGET\" >/dev/null 2>&1 &",
        "fi",
        "NEW_PID=$!",
        "sleep 10",
        "if kill -0 \"$NEW_PID\" 2>/dev/null; then",
        "  rm -f \"$BACKUP\"",
        "  log '新版本已启动'",
        "  write_status installed '升级完成，新版本已稳定启动' 0",
        "else",
        "  log '新版本启动后立即退出，开始回滚'",
        "  if [ -e \"$BACKUP\" ]; then",
        "    rm -f \"$TARGET\"",
        "    mv -f \"$BACKUP\" \"$TARGET\"",
        "    chmod 755 \"$TARGET\"",
        "    nohup \"$TARGET\" >/dev/null 2>&1 || true",
        "  fi",
        "  fail '新版本启动后立即退出，已回滚到旧版本'",
        "fi",
        "rm -f \"$0\"",
        "",
    ])

    path = Path(tempfile.gettempdir()) / f"omniform-update-{uuid.uuid4().hex}.sh"
    path.write_text(script, encoding="utf-8", newline="\n")
    path.chmod(0o755)
    with open(log_dir / "update-host.log", "ab") as host_log:
        subprocess.Popen(
            ["/bin/bash", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=host_log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            start_new_session=True,
        )
    return path
