"""Web 入口：原生 http.server + 单页前端，零第三方 Web 框架。

API:
  GET  /                         前端页面
  GET  /app.js /app.css          前端资源
  GET  /api/locales              语言注册表（前端运行时菜单）
  GET  /locales/<code>/ui.json   语言包词条（只读内置/外部包）
  GET  /locales/<code>/messages.json  后端错误词条（只读内置/外部包）
  GET  /api/targets?ext=&count=  查询可转目标（来自注册表真实查询）
  POST /api/convert              上传文件并入队，立即返回 job_id（不等转换完成）
  GET  /api/job?id=              查询任务实时状态与进度（前端轮询）
  POST /api/cancel?id=           请求取消运行中的任务（音视频转码有效）
  GET  /api/download?name=       下载输出文件
  GET  /api/update/check         检查更新清单（不下载）
  GET  /api/update/status        读取上次自动安装结果
  POST /api/update/download      下载并校验安装包到 data/updates
  POST /api/update/install       确认后静默安装并重启
  POST /api/update/rollback      确认后安装 data/updates 中的上一版
  GET  /api/update/file?name=    下载已校验的安装包

异步模型：/api/convert 只做「落盘上传 + 提交队列」就返回，转换在后台线程池执行；
长任务（视频转码）不会阻塞 HTTP，前端轮询 /api/job 更新进度条与结果。
整个进程共用一个 ConversionService，任务状态天然跨请求可见。
"""
from __future__ import annotations

import io
import json
import logging
import os
import shutil
import statistics
import sys
import threading
import time
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlencode, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

if TYPE_CHECKING:                    # 只给注解用：report 是函数内延迟导入的
    from infrastructure.report import Report

from application import auto_dispatch  # noqa: E402
from application.events import Events  # noqa: E402
from application.queue import FILES_WORKERS_MAX, default_files_workers  # noqa: E402
from bootstrap import ROOT, build_config, build_service  # noqa: E402
from domain.model import (  # noqa: E402
    ARCHIVE,
    MEDIA,
    Format,
    Formats,
    elapsed_seconds,
)
from infrastructure import fonts as font_module  # noqa: E402
from infrastructure import printing as printing_module  # noqa: E402
from infrastructure import updater as updater_module  # noqa: E402
from infrastructure.archive_codec import safe_parts  # noqa: E402
from infrastructure.storage import CONFLICT_RULES  # noqa: E402
from interfaces import lan  # noqa: E402
from interfaces import preview as preview_module  # noqa: E402
from interfaces import web_watch as watch_module  # noqa: E402

# 由桌面壳启动时置 True：区分「桌面窗口里跑的接口」与「浏览器直接打开的接口」。
# 托盘、关闭到托盘这些只在桌面壳里有意义，网页版不该看到这些开关。
DESKTOP_SHELL = False
from infrastructure.engines import cache as engine_cache  # noqa: E402
from infrastructure.engines import fontpack  # noqa: E402
from infrastructure.engines.manager import (  # noqa: E402
    EngineManager,
    JxlManager,
    OcrPackManager,
    PyArrowManager,
)
from infrastructure.job_history import sequence_of  # noqa: E402
from infrastructure.locale_packs import (  # noqa: E402
    LocalePackError,
    uninstall_pack,
)
from infrastructure.locale_store import (  # noqa: E402
    LocaleStoreError,
    apply_updates,
    catalog_status,
    check_url,
    install_entry,
    load_catalog,
    load_trusted_keys,
    update_entries,
)
from infrastructure.locales import CODE_RE, LocaleService  # noqa: E402
from infrastructure.reveal import RevealError, open_in_file_manager  # noqa: E402
from infrastructure.signature import (  # noqa: E402
    SignatureError,
    describe_code_signature,
    inspect_signer,
    require_expected_signer,
)
from infrastructure.updater import (  # noqa: E402
    UpdateError,
    acknowledge_update_receipt,
    check_update,
    download_asset,
    download_update,
    find_asset,
    find_previous_installer,
    is_installed_build,
    planned_download,
    platform_key,
    read_update_receipt,
    read_update_status,
    sha256_file,
    spawn_update_helper,
    version_from_installer_name,
)
from paths import (  # noqa: E402
    EXTERNAL_LOCALES_DIR,
    LOCALES_DIR,
    RESOURCE_ROOT,
    default_output_root,
)
from version import __version__  # noqa: E402

WEB_DIR = RESOURCE_ROOT / "web"        # 打包后前端在 _internal/web
# 品牌图随包携带（spec 把 src/resources 收进包内）；只按白名单发，不做路径拼接。
# 源码运行时 RESOURCE_ROOT 是项目根、资源实际在 src/resources，打包后在
# _MEIPASS/resources，所以两处都查（与 update_signing 找公钥同一思路）。
BRAND_DIRS = (
    RESOURCE_ROOT / "resources" / "brand",
    Path(__file__).resolve().parents[1] / "resources" / "brand",
)
BRAND_FILES = {
    "logo-icon-512.png": "image/png",
    "logo-icon-light-512.png": "image/png",
    "logo-symbol-transparent.png": "image/png",
    "logo-lockup-horizontal.png": "image/png",
    "logo.ico": "image/x-icon",
}
DEFAULT_OUTPUT_DIR = default_output_root()
# 1.64.0 以前的内置默认输出目录（软件安装目录里的 data/output）。老用户的历史记录、
# 产物都还在这里，「下载 / 预览 / 打开所在目录」的白名单必须继续放行，否则老记录全打不开。
LEGACY_OUTPUT_DIR = ROOT / "data" / "output"
LOCALE_SERVICE = LocaleService()
UPLOAD_ROOT = ROOT / ".runtime" / "temp" / "uploads"
# 失败任务的上传副本先移到这里，页面刷新后仍可点“重试”；超过 TTL 自动清理
RETRY_ROOT = ROOT / ".runtime" / "temp" / "retry"
# 下载、状态、回执、回滚必须共用同一个目录：`updater.updates_dir()` 自己解析
# 可写根（BASE_ROOT），这里再拼一次 ROOT 会和助手写入的位置分裂成两处。
UPDATE_ROOT = updater_module.updates_dir()
LOCALE_UPDATE_STATUS = ROOT / "data" / "locale-update-status.json"
RETRY_TTL_SECONDS = int(os.environ.get("OMNIFORM_RETRY_TTL", "3600"))
LOGGER = logging.getLogger(__name__)

# 官方目录为空时也可用；用户可在设置里换任意兼容目录。
BUILTIN_LOCALE_CATALOG = (
    "https://github.com/myh0420/wanxiang-omniform-locales/"
    "releases/latest/download/catalog.json"
)

# 单个请求的上传体积上限（默认 4GB，可用环境变量调整）
MAX_UPLOAD_MB = int(os.environ.get("OMNIFORM_MAX_UPLOAD_MB", "4096"))
# 首页「我的快捷」的容量：超过这个数，快捷区就该改名叫列表了
PINNED_MAX = 6
MAX_UPLOAD_BYTES = MAX_UPLOAD_MB * 1024 * 1024

# 可选引擎：Web 进程内共用一个安装器，安装状态跨请求可见
ENGINE_MANAGER = EngineManager(ROOT)
PYARROW_MANAGER = PyArrowManager(ROOT)
JXL_MANAGER = JxlManager(ROOT)
OCR_MANAGER = OcrPackManager(ROOT)


def engine_manager(engine_id: str = ""):
    """按 id 选可选引擎；空值保持旧行为（LibreOffice）。"""
    key = (engine_id or "").strip().lower()
    if key == "pyarrow":
        return PYARROW_MANAGER
    if key == "jxl":
        return JXL_MANAGER
    if key == "ocr":
        return OCR_MANAGER
    return ENGINE_MANAGER

# 设置与预设（JSON 落 data/config.json，与 CLI 共用同一个文件）
_config_store = None
_config_lock = threading.Lock()


def get_config():
    global _config_store
    if _config_store is None:
        with _config_lock:
            if _config_store is None:
                _config_store = build_config()
    return _config_store


def output_root() -> Path:
    """当前输出目录：设置页可改，下载也按它解析，避免两处不一致。"""
    svc = get_service()
    storage = getattr(svc, "storage", None)
    root = getattr(storage, "default_dir", None)
    return Path(root) if root else DEFAULT_OUTPUT_DIR


def output_roots() -> list[Path]:
    """允许「打开所在目录」的根：当前输出目录 + 内置默认 + 老版本的默认（兼容旧历史）。"""
    roots: list[Path] = []
    for candidate in (output_root(), DEFAULT_OUTPUT_DIR, LEGACY_OUTPUT_DIR):
        try:
            resolved = Path(candidate).resolve()
        except OSError:
            continue
        if resolved not in roots:
            roots.append(resolved)
    return roots


def _under_roots(target: Path, roots: list[Path]) -> bool:
    """target 是否落在任一允许根之下（含根本身）。"""
    try:
        resolved = Path(target).resolve()
    except OSError:
        return False
    for root in roots:
        if resolved == root or root in resolved.parents:
            return True
    return False


def output_path_of(job) -> str:
    """任务产物的绝对路径；没有产物时返回空串。"""
    out = getattr(job, "output", None)
    if out is None:
        return ""
    try:
        return str(Path(out).resolve())
    except OSError:
        return str(out)


def _guarded_status(manager) -> dict:
    """一次探测炸了不该带走整页。

    真会炸的地方：坏安装（wheel 半解）、缺 DLL、被安全软件拦掉的 import——
    `manager.status()` 里是裸 `importlib.import_module()`，异常会一路穿上来。
    以前它直接让 `/api/settings` 500；现在页面改成「先给 pending」之后，异常只剩
    一个去处：后台线程吞掉、结论永远是空 → 页面永远停在「正在探测引擎…」。
    所以这里逐个兜住，坏掉的那一个如实报「探测出错」，其余引擎照常显示。
    """
    try:
        return manager.status()
    except Exception as exc:      # noqa: BLE001 - 兜的就是任意探测期异常
        spec = getattr(manager, "spec", None)
        return {
            "id": getattr(spec, "key", "unknown"),
            "name": getattr(spec, "name", "引擎"),
            "path": "",
            "ready": False,
            "optional": True,     # 别把「坏了」算成「必需引擎缺失」，否则顶栏一直是红的
            "source": "missing",
            "state": "failed",
            "progress": 0,
            # 明确标出来：这一行是「探不出来」，不是「没装」。前端据此挂重试，
            # 而不是去嗅探 message 里有没有「探测出错」四个字。
            "probe_failed": True,
            "message": f"探测出错：{type(exc).__name__}: {exc}",
        }


def engine_status() -> list[dict]:
    """检查外部引擎是否就位（只看路径，不启动进程，避免设置页卡住）。"""
    from paths import tool_roots

    def probe(env_key: str, *candidates: Path, label: str, engine_id: str,
              commands: tuple[str, ...] = ()) -> dict:
        def hit(path: str, source: str) -> dict:
            return {"id": engine_id, "name": label, "path": path,
                    "ready": True, "source": source}

        env = os.environ.get(env_key)
        if env and Path(env).exists():
            return hit(env, env_key)
        for cand in candidates:
            if cand.exists():
                return hit(str(cand), "bundled")
        # Linux/macOS 常见做法是用系统包管理器装 ffmpeg/unrar，而不是塞进
        # tools/；只查包内路径会把 /usr/bin/ffmpeg 误报成缺失。
        for command in commands:
            found = shutil.which(command)
            if found:
                return hit(found, "PATH")
        return {"id": engine_id, "name": label, "path": "",
                "ready": False, "source": "missing"}

    roots = tool_roots()
    # 候选顺序按平台来：Linux 包里没有 .exe，先查 .exe 会命中构建机上遗留的
    # Windows 二进制，设置页显示「就绪」但实际执行不了（1.43.11 真踩过）。
    if os.name == "nt":
        ffmpeg_names = ("ffmpeg.exe", "ffmpeg")
        unrar_names = ("UnRAR.exe", "unrar")
    else:
        ffmpeg_names = ("ffmpeg",)
        unrar_names = ("unrar", "UnRAR")
    ffmpeg = [root / "tools" / "ffmpeg" / name
              for root in roots for name in ffmpeg_names]
    unrar = [root / "tools" / "unrar" / name
             for root in roots for name in unrar_names]
    gs_names = (("gswin64c.exe", "gswin32c.exe", "gs.exe") if os.name == "nt"
                else ("gs", "gswin64c"))
    ghostscript = [root / "tools" / "ghostscript" / "bin" / name
                   for root in roots for name in gs_names]
    ghostscript += [root / "tools" / "ghostscript" / name
                    for root in roots for name in gs_names]
    return [
        probe("FFMPEG_PATH", *ffmpeg, label="FFmpeg", engine_id="ffmpeg",
              commands=("ffmpeg",)),
        probe("UNRAR_PATH", *unrar, label="UnRAR", engine_id="unrar",
              commands=("unrar", "UnRAR")),
        _guarded_status(ENGINE_MANAGER),
        # Ghostscript 紧跟 LibreOffice：两者都是文档引擎，设置页里挨着
        # 显示，用户一眼能看出「文档转换」这一组缺什么。
        probe("GS_PATH", *ghostscript, label="Ghostscript",
              engine_id="ghostscript", commands=("gswin64c", "gs", "gswin32c")),
        _guarded_status(PYARROW_MANAGER),
        _guarded_status(JXL_MANAGER),
        _guarded_status(OCR_MANAGER),
    ]


# 引擎行的内存快照与磁盘缓存。engine_status() 每次都要 import pyarrow /
# pillow_jxl / rapidocr，冷进程实测 6 秒；页面每开一次设置页都跑一遍不可接受。
_ENGINE_ROWS: tuple[float, list[dict]] = (0.0, [])
# 代次：每次真正写入 _ENGINE_ROWS 就 +1。判断「等锁期间别人刷新过」只能靠它，
# 不能靠时间戳——Windows 上 time.time() 精度约 15.6 ms，连续两次调用同值。
_ENGINE_ROWS_GEN = 0
_ENGINE_ROWS_TTL = 60.0
_ENGINE_ROWS_LOCK = threading.Lock()
_ENGINE_REFRESHING = False
# 上一次后台探测的异常（一行字符串）。结论为空 + 有异常 = 页面该显示「探测失败」
# 并给一个重试出口，而不是永远转着「正在探测引擎…」。
_ENGINE_LAST_ERROR = ""


def _absolute_rows(rows: list[dict]) -> list[dict]:
    """缓存行补齐安装器自己的实时字段（state/progress/message 不落盘）。"""
    filled: list[dict] = []
    for row in rows:
        item = dict(row)
        ready = bool(item.get("ready"))
        # 上次是「探不出来」的行，读回来仍得是失败态：写成 idle/「未安装」就等于
        # 把一个坏安装谎报成没装，前端也不会再给「重新探测」。
        item.setdefault("state", "failed" if item.get("probe_failed") else "idle")
        item.setdefault("progress", 100 if ready else 0)
        item.setdefault("message", "已就位" if ready
                        else ("探测出错" if item.get("probe_failed") else "未安装"))
        item["cached"] = True
        filled.append(item)
    return filled


def engine_status_cached(*, fresh: bool = False) -> list[dict]:
    """优先内存快照，其次磁盘缓存，最后才真探测。

    `fresh=True` 跳过两层缓存直接探测（诊断、预热、装完引擎后用）。并发调用会被
    一把锁串起来，后来者若发现别人已经刷新过就直接用那份结果，不重复 import。
    """
    global _ENGINE_ROWS, _ENGINE_ROWS_GEN
    stamp, rows = _ENGINE_ROWS
    if not fresh and rows and time.time() - stamp < _ENGINE_ROWS_TTL:
        return rows
    generation = _ENGINE_ROWS_GEN      # 必须在拿锁前读，否则永远相等
    hit_disk = False
    with _ENGINE_ROWS_LOCK:
        stamp, rows = _ENGINE_ROWS
        if rows and _ENGINE_ROWS_GEN > generation:
            return rows              # 等锁期间别人刷新过，用他那份
        if not fresh:
            cached = engine_cache.load()
            if cached:
                rows = _absolute_rows(cached)
                _ENGINE_ROWS = (time.time(), rows)
                _ENGINE_ROWS_GEN += 1
                hit_disk = True
        if not hit_disk:
            rows = engine_status()
            _ENGINE_ROWS = (time.time(), rows)
            _ENGINE_ROWS_GEN += 1
    if hit_disk:
        # 磁盘缓存最多 12 小时，先把旧结论给页面，后台补一次真实探测。
        _refresh_engine_rows_in_background()
        return rows
    engine_cache.save(rows)
    return rows


def _refresh_engine_rows_in_background() -> None:
    global _ENGINE_REFRESHING
    # 抢不到锁就说明已经有人在探（启动预热就在跑 soffice --version），排队只会
    # 让线程越摞越多，结论也一样：等他那份就好。
    if not _ENGINE_ROWS_LOCK.acquire(blocking=False):
        return
    try:
        if _ENGINE_REFRESHING:
            return
        _ENGINE_REFRESHING = True
    finally:
        _ENGINE_ROWS_LOCK.release()

    def work() -> None:
        global _ENGINE_REFRESHING, _ENGINE_LAST_ERROR
        try:
            engine_status_cached(fresh=True)
            _ENGINE_LAST_ERROR = ""
        except Exception as exc:      # 后台刷新失败不影响已经返回的旧结论
            _ENGINE_LAST_ERROR = f"{type(exc).__name__}: {exc}"
        finally:
            with _ENGINE_ROWS_LOCK:
                _ENGINE_REFRESHING = False

    threading.Thread(target=work, name="engine-rows-refresh", daemon=True).start()


def engine_rows_for_page() -> tuple[list[dict], bool, str]:
    """设置页专用：绝不在请求路径上做真实探测。

    冷进程里 `engine_status()` 要 import pyarrow / pillow_jxl / rapidocr，本机实测
    一轮 3.0 秒（ffmpeg 与 soffice 各要起一次子进程）。设置页一开就打这个接口，
    用户看到的就是「点了设置没反应」——跟当初缓存统计堵界面是同一个毛病。
    因此：有旧结论就先给旧的（过期了在后台补），一份都没有就踢后台、本次返回空，
    让前端显示「正在探测」并自己回来问。
    """
    global _ENGINE_ROWS, _ENGINE_ROWS_GEN
    # 无锁读一次快照：`_ENGINE_ROWS` 是元组整体赋值，读到的要么新要么旧，不会读到半份。
    # 这里绝不能 `with _ENGINE_ROWS_LOCK` —— 启动预热线程正抱着这把锁跑 `soffice --version`，
    # 本机实测十几秒，设置页就会陪着等十几秒（实测 12.5 秒）。
    stamp, rows = _ENGINE_ROWS
    from_disk = False
    if not rows and _ENGINE_ROWS_LOCK.acquire(blocking=False):
        try:
            stamp, rows = _ENGINE_ROWS
            if not rows:
                cached = engine_cache.load()
                if cached:
                    rows = _absolute_rows(cached)
                    _ENGINE_ROWS = (time.time(), rows)
                    _ENGINE_ROWS_GEN += 1
                    stamp = time.time()
                    from_disk = True
        finally:
            _ENGINE_ROWS_LOCK.release()
    pending = not rows
    stale = bool(rows) and time.time() - stamp > _ENGINE_ROWS_TTL
    # 先把「这次请求已知的异常」取下来再踢后台：后台线程可能在返回前就把新的
    # 失败写进去，那样同一个请求会同时报 pending 和 error，自相矛盾。
    error = "" if rows else _ENGINE_LAST_ERROR
    if error:
        pending = False      # 已经有结论了（失败），再报「正在探测」就是自相矛盾
    # 缓存里带着「探不出来」的行时也得补一次真探测：用户可能刚修好安装，
    # 不该被一份已经写坏的快照按住（前端同时会按 probe_failed 继续回来问）。
    cached_failure = any(row.get("probe_failed") for row in rows)
    if pending or stale or from_disk or cached_failure:
        _refresh_engine_rows_in_background()   # 后台自己抢锁，抢不到就直接返回
    return rows, pending, error


def invalidate_engine_cache() -> None:
    """作废两层缓存；下次 engine_status_cached() 会重新探测。"""
    global _ENGINE_ROWS, _ENGINE_ROWS_GEN, _ENGINE_LAST_ERROR
    _ENGINE_ROWS = (0.0, [])
    _ENGINE_ROWS_GEN += 1
    _ENGINE_LAST_ERROR = ""
    engine_cache.invalidate()


def note_engine_ready(engine_id: str) -> None:
    """安装轮询发现某引擎刚就位时，把旧缓存里「缺失」的结论作废。"""
    _, rows = _ENGINE_ROWS
    for row in rows:
        if row.get("id") == engine_id and not row.get("ready"):
            invalidate_engine_cache()
            return


def locale_catalog_url(cfg: dict | None = None) -> str:
    cfg = cfg if cfg is not None else get_config()
    return (str(cfg.get("locale_catalog_url") or "").strip()
            or BUILTIN_LOCALE_CATALOG)


def locale_trusted_keys() -> dict[str, bytes]:
    return load_trusted_keys(LOCALES_DIR / "trusted_keys.json",
                             EXTERNAL_LOCALES_DIR / "trusted_keys.json")


def locale_require_signature(cfg: dict | None = None) -> bool:
    cfg = cfg if cfg is not None else get_config()
    return cfg.get("locale_require_signature") is True


def read_locale_update_status() -> dict:
    try:
        data = json.loads(LOCALE_UPDATE_STATUS.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def write_locale_update_status(data: dict) -> None:
    try:
        LOCALE_UPDATE_STATUS.parent.mkdir(parents=True, exist_ok=True)
        tmp = LOCALE_UPDATE_STATUS.with_name(LOCALE_UPDATE_STATUS.name + ".tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2),
                       encoding="utf-8")
        os.replace(tmp, LOCALE_UPDATE_STATUS)
    except OSError as exc:
        LOGGER.warning("语言包更新状态写入失败：%s", exc)


def installed_locale_packs() -> list[dict]:
    packs = []
    for info in LOCALE_SERVICE.languages:
        external = (EXTERNAL_LOCALES_DIR / info.code / "ui.json").is_file()
        builtin = (LOCALES_DIR / info.code / "ui.json").is_file()
        packs.append({
            "code": info.code,
            "nativeName": info.native_name,
            "englishName": info.english_name,
            "version": info.version,
            "builtin": builtin,
            "external": external,
        })
    return packs


def _catalog_for_request() -> dict:
    url = locale_catalog_url()
    if not url:
        raise LocaleStoreError("locale.catalog_unconfigured")
    return load_catalog(url)


def _recover_language_setting() -> None:
    """卸载当前语言后，把设置回落到默认语言，避免设置页显示不存在的语言。"""
    cfg = get_config()
    if cfg.get("language") in (None, "", "auto"):
        return
    if LOCALE_SERVICE.normalize(cfg.get("language")) is None:
        cfg.set("language", LOCALE_SERVICE.default)


def run_locale_update(*, dry_run: bool = False) -> dict:
    """检查并更新所有已安装外部语言包；手动与后台共用。"""
    catalog = _catalog_for_request()
    trusted = locale_trusted_keys()
    require = locale_require_signature() or catalog.get("requireSignature")
    if dry_run:
        plans = update_entries(catalog, LOCALE_SERVICE, EXTERNAL_LOCALES_DIR)
        return {
            "updated": 0,
            "failed": 0,
            "results": [{"code": item["code"], "ok": True,
                         "version": item["version"], "dryRun": True}
                        for item in plans],
        }
    result = apply_updates(catalog, LOCALE_SERVICE, EXTERNAL_LOCALES_DIR,
                           trusted=trusted, require_signature=require)
    _recover_language_setting()
    write_locale_update_status({
        "state": "failed" if result["failed"] else "ok",
        "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "updated": result["updated"],
        "failed": result["failed"],
        "results": result["results"],
    })
    return result


_locale_auto_started = False
_locale_auto_lock = threading.Lock()


def start_locale_auto_update() -> None:
    """启动时按设置拉起后台检查；测试和命令行可用环境变量关掉。"""
    global _locale_auto_started
    if os.environ.get("OMNIFORM_DISABLE_LOCALE_AUTO_UPDATE") == "1":
        return
    cfg = get_config()
    if cfg.get("locale_auto_update") is not True or not locale_catalog_url(cfg):
        return
    with _locale_auto_lock:
        if _locale_auto_started:
            return
        _locale_auto_started = True
    delay = max(1.0, float(os.environ.get("OMNIFORM_LOCALE_AUTO_UPDATE_DELAY",
                                         "30")))
    interval = max(300.0, float(os.environ.get(
        "OMNIFORM_LOCALE_AUTO_UPDATE_INTERVAL", "86400")))

    def loop() -> None:
        time.sleep(delay)
        while True:
            if get_config().get("locale_auto_update") is not True:
                time.sleep(min(interval, 60.0))
                continue
            try:
                run_locale_update()
            except (LocalePackError, OSError, ValueError) as exc:
                LOGGER.warning("语言包自动更新失败：%s", exc)
                write_locale_update_status({
                    "state": "failed",
                    "at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                    "message": str(exc),
                })
            time.sleep(interval)

    threading.Thread(target=loop, name="locale-auto-update",
                     daemon=True).start()


def _output_subdirs(cfg) -> str:
    value = str(cfg.get("output_subdirs") or "none")
    return value if value in ("none", "date", "source", "type") else "none"


def _conflict_rule(cfg) -> str:
    value = str(cfg.get("conflict") or "rename")
    return value if value in CONFLICT_RULES else "rename"


def _history_limit(cfg) -> int:
    try:
        value = int(cfg.get("history_limit", 500))
    except (TypeError, ValueError):
        value = 500
    return min(5000, max(20, value))


def tray_available() -> bool:
    """桌面壳有没有托盘组件（pystray 装没装）。

    设置页靠这个把两块开关分成「能开」和「只能看说明」两态：装了才有托盘，
    没装就直说，不留一个点了没反应的复选框。
    """
    try:
        from infrastructure import tray

        return tray.available()
    except Exception:
        return False


# 缓存体量统计要递归走目录（`.runtime/temp` 这类目录动辄上万个小文件），
# 本机实测冷跑 2 秒上下、磁盘被别的任务占着时能到 20 秒以上。以前每次
# `/api/settings` 都现算一遍，而设置页一开、应用一启动就会打这个接口 ——
# 界面就卡在「设置打不开」上，`test_web_async` 甚至因为它超时。
# 现在：结果缓存 60 秒，过期就在后台线程重算，接口永远不阻塞；清理动作
# 那种「用户确实要看新数字」的场合才同步重算。
_HOUSEKEEPING_TTL = 60.0          # 历史行数：只读一个文件，60 秒足够新
# 缓存体量实测 1.1 GB 要 40 秒（本机 .runtime/temp 里堆着历次上传的残渣）。
# 它不是实时指标：设置页打开时看一眼就够，10 分钟内不必再走一遍磁盘。
_HOUSEKEEPING_CACHE_TTL = 600.0
_HOUSEKEEPING_LOCK = threading.Lock()
_HOUSEKEEPING_CACHE: dict = {"at": 0.0, "payload": None}    # 慢面：缓存目录体量
_HOUSEKEEPING_HISTORY: dict = {"at": 0.0, "payload": None}  # 快面：历史行数与大小
_HOUSEKEEPING_BUSY = False


def _scan_history() -> dict:
    """快面：历史文件的行数与大小。读一个文件，毫秒级，可以在请求里算。

    以前这两面和缓存体量一起算，于是设置页首屏要等 40 秒才知道「历史记录
    500 条」——一条本来随手就能答的数字。拆开：这面同步给，缓存体量后台补。
    """
    from infrastructure.maintenance import dir_usage, human_size

    svc = get_service()
    store = getattr(svc, "history_store", None)
    history_path = Path(getattr(store, "path", "")) if store is not None else None
    history_bytes, history_rows = (dir_usage(history_path)
                                  if history_path is not None else (0, 0))
    # 历史行数按文件里实际行数算，dir_usage 给的是「文件数」=1，这里单独数
    if history_path is not None and history_path.is_file():
        try:
            history_rows = sum(1 for line in
                               history_path.read_text(encoding="utf-8",
                                                      errors="replace").splitlines()
                               if line.strip())
        except OSError:
            history_rows = 0
    return {
        "history_path": str(history_path) if history_path else "",
        "history_bytes": history_bytes,
        "history_size": human_size(history_bytes),
        "history_rows": history_rows,
    }


def _scan_cache_usage() -> dict:
    """慢面：缓存目录体量。只在后台线程或用户点清理后调用（本机实测 40 秒）。"""
    from infrastructure.maintenance import dir_usage, human_size

    entries = []
    for key, path in _cache_dirs().items():
        size, _files = dir_usage(path)
        entries.append({
            "key": key,
            "path": str(path),
            "bytes": size,
            "size": human_size(size),
            "exists": Path(path).exists(),
        })
    total = sum(item["bytes"] for item in entries)
    return {"caches": entries, "cache_bytes": total, "cache_size": human_size(total)}


def _compose_housekeeping(history: dict | None, caches: dict | None,
                          stale: bool = False) -> dict:
    """两面的数字拼成设置页要的那一份；缺哪面就用「还不知道」的形状占位。"""
    history = history or {}
    caches = caches or {}
    payload = {
        "pending": history.get("history_rows") is None,
        "caches_pending": "cache_bytes" not in caches,
        "history_path": history.get("history_path", ""),
        "history_bytes": history.get("history_bytes"),
        "history_size": history.get("history_size", ""),
        "history_rows": history.get("history_rows"),
        "caches": caches.get("caches", []),
        "cache_bytes": caches.get("cache_bytes"),
        "cache_size": caches.get("cache_size", ""),
        "retry": retry_cache_view(),
    }
    if stale:
        payload["stale"] = True
    return payload


def _warm_housekeeping() -> None:
    """起一个后台线程重算缓存体量；已在算就不重复起。"""
    global _HOUSEKEEPING_BUSY
    with _HOUSEKEEPING_LOCK:
        if _HOUSEKEEPING_BUSY:
            return
        _HOUSEKEEPING_BUSY = True

    def work() -> None:
        global _HOUSEKEEPING_BUSY
        try:
            caches = _scan_cache_usage()
            with _HOUSEKEEPING_LOCK:
                _HOUSEKEEPING_CACHE["payload"] = caches
                _HOUSEKEEPING_CACHE["at"] = time.time()
                _HOUSEKEEPING_BUSY = False
        except Exception:                     # noqa: BLE001 - 统计失败不该拖垮设置页
            logging.exception("缓存体量统计失败")
            with _HOUSEKEEPING_LOCK:
                _HOUSEKEEPING_BUSY = False

    threading.Thread(target=work, name="housekeeping", daemon=True).start()


def housekeeping_view(refresh: bool = False) -> dict:
    """历史与缓存的体量与位置：设置页「清理」区直接展示这些数字。

    ``refresh=True`` 同步重算两面（清理完要马上看到新数字）；否则历史同步算、
    缓存体量走缓存：过期只会在后台重算，绝不把 HTTP 请求堵在磁盘上。
    """
    now = time.time()
    if refresh:
        history = _scan_history()
        caches = _scan_cache_usage()
        with _HOUSEKEEPING_LOCK:
            _HOUSEKEEPING_HISTORY.update({"payload": history, "at": now})
            _HOUSEKEEPING_CACHE.update({"payload": caches, "at": now})
        return _compose_housekeeping(history, caches)

    with _HOUSEKEEPING_LOCK:
        history = _HOUSEKEEPING_HISTORY["payload"]
        history_age = now - float(_HOUSEKEEPING_HISTORY["at"] or 0)
        caches = _HOUSEKEEPING_CACHE["payload"]
        caches_age = now - float(_HOUSEKEEPING_CACHE["at"] or 0)
    if history is None or history_age >= _HOUSEKEEPING_TTL:
        history = _scan_history()
        with _HOUSEKEEPING_LOCK:
            _HOUSEKEEPING_HISTORY.update({"payload": history, "at": now})
    stale = False
    if caches is None or caches_age >= _HOUSEKEEPING_CACHE_TTL:
        stale = caches is not None
        _warm_housekeeping()
    return _compose_housekeeping(history, caches, stale=stale)


def _cache_dirs() -> dict[str, Path]:
    """可重建的缓存目录：键给界面做文案，值给清理用。"""
    base = Path(ROOT)
    return {
        "preview": base / ".runtime" / "preview_pdf",
        "temp": base / ".runtime" / "temp",
        "downloads": base / "data" / "downloads",
        "route": Path(output_root()) / ".route-tmp",
    }


def cache_cleanup() -> dict:
    """清掉缓存与临时文件；历史单独一个入口，不在这里顺手删。"""
    from infrastructure.maintenance import clear_dir, human_size

    freed = 0
    detail = []
    for key, path in _cache_dirs().items():
        size, removed = clear_dir(path)
        freed += size
        detail.append({"key": key, "bytes": size, "removed": removed})
    return {"freed_bytes": freed, "freed": human_size(freed), "items": detail}


def history_cleanup() -> dict:
    """清空转换历史文件；本次进程里的任务列表不受影响。

    真正的读/删逻辑在 HistoryStore.clear() 里，命令行 `history --clear` 走同一份，
    免得两处口径不一（一处数行另一处不数、一处删不掉另一处假装成功）。
    """
    svc = get_service()
    store = getattr(svc, "history_store", None)
    if store is None:
        return {"cleared": 0}
    try:
        return {"cleared": store.clear()}
    except Exception:
        return {"cleared": 0}


def history_delete(job_ids) -> dict:
    """删掉点名的历史记录，返回「删了哪些 / 没找到哪些 / 还在跑哪些」。

    三件事必须一起做，少一件用户就会发现「删了又回来」：

    1. 磁盘那份走 `HistoryStore.remove()`——和命令行 `history --delete` 同一个实现，
       序号口径一致，坏行原样保留；
    2. 本次运行的内存台账也要丢（`forget_jobs`），否则历史页合并出来的列表里
       这几条还在；
    3. 缓存体量缓存作废，否则设置页还显示删之前的行数。

    只接受 `job-<数字>` 这种形状的 id：历史页拿到的就是它，别的字符串既定位不到
    记录，也容易被拼成意外的值。上限 200 条，防一次误点全删。
    """
    svc = get_service()
    store = getattr(svc, "history_store", None)
    picked: list[str] = []
    for raw in list(job_ids)[:200]:
        jid = str(raw or "").strip()
        if jid.startswith("job-") and jid[4:].isdigit() and jid not in picked:
            picked.append(jid)

    forgotten, running = svc.forget_jobs(picked) if picked else ([], [])
    # 还在跑的那几条不删记录：进度还没落定，删了等于把「正在转」抹掉
    deletable = [jid for jid in picked if jid not in running]
    deleted: list[int] = []
    missing: list[int] = []
    if store is not None and deletable:
        deleted, missing = store.remove([sequence_of(jid) for jid in deletable])
    with _HOUSEKEEPING_LOCK:
        # 行数变了，设置页那两个数字都要重算（历史大小直接变，缓存体量也含一次性残留）
        _HOUSEKEEPING_HISTORY["at"] = 0.0
        _HOUSEKEEPING_CACHE["at"] = 0.0
    return {
        "deleted": len(deleted),
        "sequences": deleted,
        "missing": missing,
        "forgotten": len(forgotten),
        "running": running,
    }


def settings_view() -> dict:
    cfg = get_config()
    current = output_root()
    previous = find_previous_installer(UPDATE_ROOT, __version__)
    engine_rows, engines_pending, engines_error = engine_rows_for_page()
    language = LOCALE_SERVICE.normalize(cfg.get("language"), allow_auto=True)
    if language is None:
        language = LOCALE_SERVICE.default
    return {
        "output_dir": str(current),
        "output_dir_exists": Path(current).is_dir(),
        "output_dir_custom": str(Path(current)) != str(DEFAULT_OUTPUT_DIR),
        "default_output_dir": str(DEFAULT_OUTPUT_DIR),
        "language": language,
        "default_language": LOCALE_SERVICE.default,
        "available_languages": LOCALE_SERVICE.registry_payload()["languages"],
        "locale_packs": installed_locale_packs(),
        "locale_catalog_url": locale_catalog_url(cfg),
        "locale_auto_update": cfg.get("locale_auto_update") is True,
        "locale_require_signature": locale_require_signature(cfg),
        "locale_trusted_keys": sorted(locale_trusted_keys()),
        "locale_update_status": read_locale_update_status(),
        "version": __version__,
        "update_configured": bool(manifest_url(cfg)),
        "auto_install_supported": is_installed_build(),
        "allow_unsigned_updates": unsigned_updates_allowed(cfg),
        "update_status": read_update_status(),
        "update_receipt": read_update_receipt(),
        "update_previous": previous.name if previous else "",
        "engines": engine_rows,
        # 探测还没跑完：前端据此先显示「正在探测」，过一会儿自己回来问
        "engines_pending": engines_pending,
        # 一份结论都没探出来、且后台报了异常：页面显示失败原因 + 重试出口
        "engines_error": engines_error,
        "limits": {"max_upload_mb": MAX_UPLOAD_MB},
        # 产物抽检 / 输出规则 / 历史与缓存卫生（1.64.0）
        "verify_output": cfg.get("verify_output", True) is not False,
        "output_subdirs": _output_subdirs(cfg),
        "conflict": _conflict_rule(cfg),
        "history_limit": _history_limit(cfg),
        # 「同时转几个文件」：只作用在单文件池（图片/文本/表格…）。
        # 音视频固定 2、文档固定 1（LibreOffice 单实例），这两个不开放给用户调，
        # 调了也只会在同一把锁前面排队。
        "files_workers": get_service().queue.files_workers(),
        "files_workers_default": default_files_workers(),
        "files_workers_max": FILES_WORKERS_MAX,
        "housekeeping": housekeeping_view(),
        # 重试缓存单独给：它只有一两层目录，不必跟缓存体量一起等 60 秒缓存过期，
        # 否则用户刚弄出一个失败任务、进设置页却看不到这一行。
        "retry_cache": retry_cache_view(),
        # 桌面壳的托盘与完成通知（1.65.0）：网页版只回 desktop_shell=false，
        # 前端据此整块隐藏，不让浏览器用户看到无效开关。
        "desktop_shell": DESKTOP_SHELL,
        "tray_available": DESKTOP_SHELL and tray_available(),
        "notify_done": cfg.get("notify_done", True) is not False,
        "close_to_tray": cfg.get("close_to_tray", True) is not False,
    }


# ---------------------------------------------------------------- 字体闸门
#
# 原稿用的字体本机没装时，Word 会静默换成宋体，产物里一个字都不提 —— 这是
# 用户此前连续报「转出来字不对」的根因之一。这里把「缺什么、换成什么」提前
# 问出来，并把选择记住。商业字体（苹方、微软雅黑、方正…）只能换成本机等价
# 字体；只有 fontpack.CATALOG 里的开源字体才允许联网下载。


def font_decisions() -> dict[str, str]:
    """用户记住的字体选择：``{字体键: 要写进文档的字体名}``（已落盘的部分）。"""
    raw = get_config().get("font_decisions")
    if not isinstance(raw, dict):
        return {}
    out: dict[str, str] = {}
    for key, value in raw.items():
        name = str(value or "").strip()
        if str(key or "").strip() and name:
            out[str(key)] = name
    return out


# 只在本次运行有效的选择：用户没勾「记住」时也让他这一次的选择真的生效，
# 否则弹窗等于白问 —— 选了半天，转出来还是默认字体，比不弹更糟。
FONT_SESSION_DECISIONS: dict[str, str] = {}


def effective_font_decisions() -> dict[str, str]:
    """落盘的选择 + 本次会话的临时选择，后者优先。"""
    merged = font_decisions()
    merged.update(FONT_SESSION_DECISIONS)
    return merged


def apply_font_overrides() -> None:
    """把记住的选择灌进文档引擎；导入失败不影响转换主流程。"""
    try:
        from infrastructure.engines.document import set_font_overrides
    except Exception:                       # pragma: no cover - 兜底
        return
    set_font_overrides(effective_font_decisions())


def remember_font_decision(font_name: str, family: str,
                           *, persist: bool = True) -> dict[str, str]:
    """记住「这个原字体用哪个字体替代」，并立刻生效。

    ``persist=False`` 时只在本进程内生效：用户没勾「记住选择」就走这条路。
    """
    key = font_module.norm_key(font_module.clean_font_name(font_name))
    family = str(family or "").strip()
    if not key or not family:
        return effective_font_decisions()
    if persist:
        decisions = font_decisions()
        decisions[key] = family
        get_config().set("font_decisions", decisions)
    FONT_SESSION_DECISIONS[key] = family
    apply_font_overrides()
    return effective_font_decisions()


def forget_font_decision(font_name: str) -> dict[str, str]:
    """忘掉某个字体的选择（用户想重新被问一次）。"""
    key = font_module.norm_key(font_module.clean_font_name(font_name))
    decisions = font_decisions()
    if decisions.pop(key, None) is not None:
        get_config().set("font_decisions", decisions)
    FONT_SESSION_DECISIONS.pop(key, None)
    apply_font_overrides()
    return effective_font_decisions()


# 字体包安装是异步的：一个 17MB 的文件在慢链路下要几分钟，同步等会把 HTTP
# 线程焊死，前端也只能转圈。桌面壳里没有「多开标签页」这回事，所以全局只留
# 一份状态就够，不需要按 font_id 分表。
FONT_INSTALL_STATE: dict = {
    "running": False,
    "font_id": "",
    "percent": 0,
    "message": "",
    "error": None,
    "result": None,
}
_FONT_INSTALL_LOCK = threading.Lock()


def _font_install_progress(percent: int, message: str) -> None:
    with _FONT_INSTALL_LOCK:
        FONT_INSTALL_STATE["percent"] = max(0, min(100, int(percent)))
        FONT_INSTALL_STATE["message"] = message


def _run_font_install(font_id: str, font_name: str,
                      remember: bool = True) -> None:
    """后台线程：下载 → 校验 → 安装 → 记住映射。"""
    try:
        result = fontpack.install(font_id, progress=_font_install_progress)
    except fontpack.FontPackError as exc:
        with _FONT_INSTALL_LOCK:
            FONT_INSTALL_STATE.update(
                running=False, error=exc.code, message=str(exc),
                result={"code": exc.code, "detail": str(exc),
                        "params": exc.params})
        return
    except Exception as exc:                # 未预料的错误也要落地，不能静默
        with _FONT_INSTALL_LOCK:
            FONT_INSTALL_STATE.update(
                running=False, error="font.install_failed",
                message=str(exc),
                result={"code": "font.install_failed", "detail": str(exc)})
        return

    family = result.get("family") or ""
    if font_name and family:
        remember_font_decision(font_name, family, persist=remember)
    with _FONT_INSTALL_LOCK:
        FONT_INSTALL_STATE.update(
            running=False, error=None, percent=100,
            message=f"{result.get('label', font_id)} 已安装",
            result=result)


# 全进程共用一个服务实例（转换队列、任务表都在它里面）
_service = None
_service_lock = threading.Lock()
_update_lock = threading.Lock()
_installing = False
# 只有本进程校验过 SHA-256 的下载才允许通过 /api/update/file 取走。
# 用一个集合而不是「文件名前缀是 OmniForm-Setup- 且 .exe」来判，
# 是因为清单可以给 Linux 平台 AppImage/deb/tar.gz，前缀规则会把它们全挡掉。
_verified_update_names: set[str] = set()

# 正在下载的目标：文件名 → 清单声明的总字节。只给 /api/update/download/progress
# 读，避免为了一个进度条每次轮询都重新拉一遍清单（那会 800ms 打一次 GitHub）。
_download_targets: dict[str, int] = {}


# 打包版默认从公开 Release 仓库检查更新；源码运行不写死，避免误触发。
# 清单地址的解析规则放在 infrastructure/updater.py，CLI 与网页共用一套，
# 免得「网页说没配更新源、命令行却连得通」这种两套逻辑的老问题。
BUILTIN_UPDATE_MANIFEST = updater_module.BUILTIN_UPDATE_MANIFEST


def manifest_url(cfg: dict | None = None) -> str:
    cfg = cfg if cfg is not None else get_config()
    return updater_module.default_manifest_url(cfg)


def unsigned_updates_allowed(cfg: dict | None = None) -> bool:
    """未签名通道默认关闭；开启后只接受 NotSigned，不接受坏签名/不受信证书。"""
    cfg = cfg if cfg is not None else get_config()
    return cfg.get("allow_unsigned_updates") is True


def _exit_process() -> None:
    """安装助手已接管；硬退出，避免桌面壳或后台线程拖住旧进程。"""
    os._exit(0)


# 一次最多打包多少页图：60 页 × 1600px 的 PNG 已经是几十 MB，
# 再往上用户等的是几十秒的黑屏，不如让他分批。
PAGE_EXPORT_MAX = 60


def _parse_page_spec(spec: str, total: int) -> list[int] | None:
    """把「1-3,7」解析成 [1,2,3,7]；写法完全认不出来时给 None。

    宽松处理是故意的：手输页码的人会写中文逗号、空格、倒序的 7-3，
    这些都当成合法输入纠正过来，只有「一个数都没解析出来」才算错。
    """
    if not spec:
        return list(range(1, total + 1))
    text = (spec.replace("，", ",").replace("、", ",")
            .replace("－", "-").replace("—", "-").replace("~", "-"))
    wanted: list[int] = []
    seen: set[int] = set()
    found = False
    for chunk in text.split(","):
        chunk = chunk.strip()
        if not chunk:
            continue
        for part in chunk.split():
            lo: int | None = None
            hi: int | None = None
            if "-" in part:
                left, _, right = part.partition("-")
                lo = _int_or_none(left)
                hi = _int_or_none(right)
                if lo is None and hi is None:
                    continue
            else:
                lo = _int_or_none(part)
                if lo is None:
                    continue
                hi = lo
            found = True
            if lo is None:            # 「-5」= 从第 1 页到第 5 页
                lo = 1
            if hi is None:            # 「7-」= 从第 7 页到末尾
                hi = total
            lo, hi = min(lo, hi), max(lo, hi)
            for page in range(max(1, lo), min(total, hi) + 1):
                if page not in seen:
                    seen.add(page)
                    wanted.append(page)
    if not found:
        return None
    return wanted


def _int_or_none(raw: str) -> int | None:
    raw = (raw or "").strip()
    if not raw or not raw.lstrip("+-").isdigit():
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _rmtree_retry(target: Path, attempts: int = 3) -> bool:
    """删目录，失败就短退避重试。

    Windows 上转换刚结束时文件句柄可能还没被引擎进程释放（soffice / ffmpeg
    退出有几十毫秒的尾巴），一次 rmtree 会留下半个批次目录。以前直接
    ignore_errors，于是每上传一次就在 .runtime/temp/uploads 里攒一点垃圾。
    """
    for i in range(attempts):
        try:
            shutil.rmtree(target)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            if i == attempts - 1:
                return False
            time.sleep(0.05 * (2 ** i))
    return False


def _safe_rmtree(raw, roots) -> None:
    """只删除指定根目录下的临时目录，避免被 preset 里的任意路径利用。"""
    if not raw:
        return
    try:
        target = Path(raw).resolve()
        for root in roots:
            base = root.resolve()
            if target != base and base in target.parents and target.is_dir():
                _rmtree_retry(target)
                return
    except OSError:
        pass


# 超过这个岁数的上传批次目录视作「死档」：进程被杀、断电、机器休眠硬关。
UPLOAD_SWEEP_AGE = float(os.environ.get("OMNIFORM_UPLOAD_TTL", "3600"))
# 开机清扫的耗时预算：累积几千个批次时，扫一遍几十秒会把首屏拖住，
# 超预算就先停手，剩下的留给下次启动。
SWEEP_BUDGET = float(os.environ.get("OMNIFORM_SWEEP_BUDGET", "5"))


def _sweep_stale_uploads(max_age: float = 0, budget: float = SWEEP_BUDGET) -> int:
    """清掉上传目录里的陈旧批次；返回删掉的目录数。

    只碰 batch-* / fontcheck-*，且只碰「一小时没动过」的：正在传的那一批
    mtime 是刚刚，不会被误删。这条是给崩溃/强退收尾的，正常任务结束会自己清。
    """
    if max_age <= 0:
        max_age = UPLOAD_SWEEP_AGE
    root = Path(UPLOAD_ROOT)
    if not root.is_dir():
        return 0
    now = time.time()
    deadline = now + budget
    removed = 0
    for entry in list(root.iterdir()):
        if not (entry.name.startswith("batch-")
                or entry.name.startswith("fontcheck-")):
            continue
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if now - entry.stat().st_mtime < max_age:
                continue
        except OSError:
            continue
        if _rmtree_retry(entry):
            removed += 1
        if time.time() > deadline:
            LOGGER.info("上传死档扫描超时，剩下的留到下次启动：已删 %d 个", removed)
            break
    return removed


def _sweep_stale_retries(max_age: float = 0,
                         budget: float = SWEEP_BUDGET) -> int:
    """清掉重试缓存里过期的批次目录；返回删掉的目录数。

    重试缓存用的是 threading.Timer，进程一退定时器就跟着没了，失败任务留下的
    `.runtime/temp/retry/<job>` 会一直躺在盘上；而且重启之后这些任务已经不在内存台账里，
    重试链接本来就失效（retryable 要求 not restored），留着纯粹占地方。所以开机扫一遍。
    只按「多久没动过」判，不认名字：retry 下只有任务批次，不像 uploads 混着 fontcheck。
    """
    if max_age <= 0:
        max_age = RETRY_TTL_SECONDS
    root = Path(RETRY_ROOT)
    if not root.is_dir():
        return 0
    now = time.time()
    deadline = now + budget
    removed = 0
    for entry in list(root.iterdir()):
        try:
            if entry.is_symlink() or not entry.is_dir():
                continue
            if now - entry.stat().st_mtime < max_age:
                continue
        except OSError:
            continue
        if _rmtree_retry(entry):
            removed += 1
        if time.time() > deadline:
            LOGGER.info("重试缓存扫描超时，剩下的留到下次启动：已删 %d 个", removed)
            break
    return removed


# 重试缓存的体量要递归走目录（实测 6000 个小文件 1.2 秒），不能让每次 /api/settings 都付
# 这个钱：条数现算（只列一层目录，毫秒），体量后台算、缓存 30 秒。条数变了或缓存过期就
# 标 stale，前端过一会儿再来问一次——跟 /api/history 那张「正在统计」是同一套办法。
_RETRY_SIZE = {"count": -1, "bytes": 0, "at": 0.0, "busy": False}
_RETRY_SIZE_TTL = 30.0
_RETRY_SIZE_LOCK = threading.Lock()


def _warm_retry_size(count: int) -> None:
    """后台算一次重试缓存的体量；已经在算就不重复起。"""
    with _RETRY_SIZE_LOCK:
        if _RETRY_SIZE["busy"]:
            return
        _RETRY_SIZE["busy"] = True

    def work() -> None:
        from infrastructure.maintenance import dir_usage

        try:
            size, _files = dir_usage(Path(RETRY_ROOT))
        except OSError:
            size = 0
        with _RETRY_SIZE_LOCK:
            _RETRY_SIZE.update({"count": count, "bytes": size,
                                "at": time.time(), "busy": False})

    threading.Thread(target=work, daemon=True).start()


def retry_cache_view() -> dict:
    """失败任务的重试副本占多少：批次数 + 体量。设置页「历史与缓存」展示这一行。

    它本来就在 `.runtime/temp` 里（清缓存的范围内），但混在「缓存」一个总数里，
    用户看不出这是「失败任务留着的原稿」；单独露出来才好判断要不要清。
    条数是现算的（只列一层），体量走后台缓存：太多次上传批次时递归会很慢。
    """
    from infrastructure.maintenance import human_size

    root = Path(RETRY_ROOT)
    count = 0
    if root.is_dir():
        for entry in root.iterdir():
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
            except OSError:
                continue
            count += 1
    with _RETRY_SIZE_LOCK:
        cached = dict(_RETRY_SIZE)
    # 量过（count 对得上且有值）就一直拿得到数字：过了 30 秒只是「该重算了」，
    # 不该把界面回退成「统计中…」——那会让这一行每半分钟闪一下。
    measured = count > 0 and cached["count"] == count and cached["at"] > 0
    fresh = measured and time.time() - cached["at"] < _RETRY_SIZE_TTL
    if count > 0 and not fresh:
        _warm_retry_size(count)
    return {"count": count,
            "bytes": cached["bytes"] if measured else 0,
            "size": human_size(cached["bytes"]) if measured else "",
            "ttl": RETRY_TTL_SECONDS,
            "stale": bool(count > 0 and not fresh)}


def retry_cache_cleanup() -> dict:
    """手动清空重试缓存：撤掉待执行的清理定时器，再删掉各批次目录。

    清楚写明白：清完这些失败任务就不能再点「重试」了（源文件没了），
    适合「我不想重试了，把地方腾出来」。
    """
    with _retry_lock:
        timers = list(_retry_timers.values())
        _retry_timers.clear()
    for timer in timers:
        timer.cancel()
    # 清理是要把目录真走一遍的，顺便现算一次体量——回给用户的「释放了多少」得是真的，
    # 不能拿后台缓存里那个（可能还是上一轮的数，甚至 0）。
    from infrastructure.maintenance import dir_usage, human_size

    try:
        freed_bytes, _files = dir_usage(Path(RETRY_ROOT))
    except OSError:
        freed_bytes = 0
    with _RETRY_SIZE_LOCK:
        _RETRY_SIZE.update({"count": -1, "bytes": 0, "at": 0.0})
    root = Path(RETRY_ROOT)
    removed = 0
    if root.is_dir():
        for entry in list(root.iterdir()):
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
            except OSError:
                continue
            if _rmtree_retry(entry):
                removed += 1
    return {"removed": removed, "freed_bytes": freed_bytes,
            "freed": human_size(freed_bytes)}


def _cleanup_upload(job) -> None:
    """任务成功/取消后删除本次上传的临时副本（含重试缓存）。"""
    raw = job.preset.get("upload_dir") if isinstance(job.preset, dict) else None
    _cancel_retry_timer(raw)
    _safe_rmtree(raw, (UPLOAD_ROOT, RETRY_ROOT))


_retry_timers: dict[str, threading.Timer] = {}
_retry_lock = threading.Lock()


def _cancel_retry_timer(raw) -> None:
    if not raw:
        return
    try:
        key = str(Path(raw).resolve())
    except OSError:
        return
    with _retry_lock:
        timer = _retry_timers.pop(key, None)
    if timer is not None:
        timer.cancel()


def _schedule_retry_cleanup(raw) -> None:
    _cancel_retry_timer(raw)
    try:
        key = str(Path(raw).resolve())
    except OSError:
        return

    def _purge() -> None:
        with _retry_lock:
            _retry_timers.pop(key, None)
        _safe_rmtree(key, (RETRY_ROOT,))

    timer = threading.Timer(RETRY_TTL_SECONDS, _purge)
    timer.daemon = True
    with _retry_lock:
        _retry_timers[key] = timer
    timer.start()


def _retain_failed_upload(job_id: str, job) -> None:
    """把失败任务的上传目录移到重试缓存；原上传目录仍会被清空。

    搬目录是「改名 + 改 sources」两步，中间那一刻目录已在新位置、sources 还指旧位置，
    同一进程里的 /api/history 正好读到这里就会列出一条 retryable=false 的记录，页面上的
    「重试」按钮一闪就没（CI 上就是这么丢的）。所以整段搬移连同 sources 更新都放在队列锁
    里做完——history 的 recent() 与 status() 都在同一把锁上，等不到中间态。
    """
    raw = job.preset.get("upload_dir") if isinstance(job.preset, dict) else None
    if not raw:
        return
    src = Path(raw)
    try:
        resolved = src.resolve()
        upload_base = UPLOAD_ROOT.resolve()
    except OSError:
        return
    # 重试任务再次失败：目录已经在缓存里，续租即可
    if RETRY_ROOT.resolve() in resolved.parents and resolved.is_dir():
        _schedule_retry_cleanup(resolved)
        return
    if not (upload_base in resolved.parents and resolved.is_dir()):
        return
    dest = RETRY_ROOT / str(job_id).replace("/", "_").replace("\\", "_")
    try:
        RETRY_ROOT.mkdir(parents=True, exist_ok=True)
        if dest.exists():
            # 上一个同名批次的残留：锁外删掉，别让 vm 里删一堆文件把 history 挡住
            shutil.rmtree(dest, ignore_errors=True)
    except OSError:
        pass
    with _queue_lock():
        try:
            shutil.move(str(resolved), str(dest))
        except OSError as exc:
            # 搬不动别把源删掉：目录还在原地，sources 就还指得着，用户照样能重试。
            # 以前这里无条件 rmtree，等于把「重试」这条路悄悄拆掉。
            LOGGER.warning("失败任务的上传目录搬不进重试缓存，保留原地：%s", exc)
            if not resolved.is_dir():
                _safe_rmtree(resolved, (UPLOAD_ROOT,))
            return
        # 源路径跟着目录走，否则重试时仍指向已被搬走的旧路径
        moved = []
        for source in job.sources:
            try:
                rel = Path(source).resolve().relative_to(resolved)
                moved.append(dest / rel)
            except (OSError, ValueError):
                moved.append(Path(source))
        job.sources = moved
        # 字幕、签名图片同样落在批目录里，路径要跟着搬，否则重试时找不到
        for holder in (job.preset, job.retry_preset):
            if not isinstance(holder, dict):
                continue
            for extra in ("subtitle", "stamp_image"):
                value = holder.get(extra)
                if not value:
                    continue
                try:
                    holder[extra] = str(
                        dest / Path(value).resolve().relative_to(resolved)
                    )
                except (OSError, ValueError):
                    pass
        job.preset["upload_dir"] = str(dest)
        if isinstance(job.retry_preset, dict):
            job.retry_preset["upload_dir"] = str(dest)
    _schedule_retry_cleanup(dest)
    # 多了一个待重试批次：让设置页那行的体量作废，下次进设置页会重算（条数本来就算得出来）
    with _RETRY_SIZE_LOCK:
        _RETRY_SIZE.update({"count": -1, "bytes": 0, "at": 0.0})


def _job_retryable(job) -> bool:
    """这条失败任务现在能不能点「重试」。

    必须在队列锁里判：搬上传目录是「rename 目录 + 改 job.sources」两步，
    如果只把 recent() 的快照锁住，读字段这一步照样能在两次改之间发生——
    那时目录已经走了、sources 还指旧位置，`exists()` 为假，页面上的重试按钮就没了。
    锁内只做几次 stat，毫秒级。
    """
    try:
        with _queue_lock():
            return bool(not getattr(job, "restored", False)
                        and job.status == "failed"
                        and job.error_code != "common.canceled"
                        and job.error != "已取消"
                        and job.sources
                        and all(Path(p).exists() for p in job.sources))
    except OSError:
        return False


def _queue_lock():
    """队列锁（history/status 都在这把锁上）：搬上传目录时用它挡住中间态读取。"""
    svc = _service if _service is not None else get_service()
    return svc.queue.locked()


def _handle_failed(job_id: str, job, error: str) -> None:
    if error == "已取消" or job.error_code == "common.canceled":
        _cleanup_upload(job)
    else:
        _retain_failed_upload(job_id, job)


def get_service():
    """懒加载全局 ConversionService，并挂上全局清理订阅（只挂一次）。"""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                svc = build_service(max_jobs=300)   # 常驻服务只保留最近任务，避免无限增长
                svc.subscribe(Events.DONE, lambda job_id, job, result: _cleanup_upload(job))
                svc.subscribe(Events.FAILED,
                              lambda job_id, job, error: _handle_failed(job_id, job, error))
                _service = svc
    return _service


# ---------------------------------------------------------------- 文件夹监视
_watch = None
_watch_lock = threading.Lock()

# 监视项的内置参数档：界面上「参数（可选）」除了用户存过的预设，还常驻这几个
# 质量取向。名字带 builtin: 前缀，存在监听项里就是这个字符串——不写配置，
# 也就不会被「删预设」连带清掉。quality 只对图片 / PDF 瘦身 / 音视频有意义，
# 纯格式转换（docx→pdf 之类）本来就不吃这个参数。
WATCH_BUILTIN_PREFIX = "builtin:"
WATCH_BUILTIN_PRESETS: dict[str, dict] = {
    "small": {"quality": 60, "profile": "compat"},
    "balanced": {"quality": 80, "profile": "compat"},
    "high": {"quality": 95, "profile": "compat"},
    "lossless": {"quality": 100, "profile": "compat"},
    "web": {"quality": 75, "profile": "web"},
}


def watch_preset(name: str) -> tuple[dict, bool]:
    """把一个保存过的预设翻成转换参数：名字 → (preset, 是否找到)。

    监视条目只记预设名，参数每次现取——改了预设，正在跑的监视跟着变，
    不用去监视页重填一遍。目标格式不从这里取：监视条目自己的 target / 规则
    说了算，预设只贡献质量、编码档位、字体子集和高级参数。

    名字带 ``builtin:`` 前缀的是内置档（balanced / small …）：不读配置文件，
    新机器一个预设都没存过时也能选到质量取向，删预设不会把它们一起删掉。
    """
    text = str(name or "").strip()
    if text.startswith(WATCH_BUILTIN_PREFIX):
        builtin = WATCH_BUILTIN_PRESETS.get(text[len(WATCH_BUILTIN_PREFIX):])
        return (dict(builtin), True) if builtin else ({}, False)
    entry = next((p for p in get_config().get("presets", [])
                  if isinstance(p, dict) and p.get("name") == name), None)
    if entry is None:
        return {}, False
    try:
        quality = int(entry.get("quality", 85))
    except (TypeError, ValueError):
        quality = 85
    preset: dict = {"quality": max(1, min(100, quality)),
                    "profile": str(entry.get("profile") or "compat")}
    font_subset = str(entry.get("font_subset") or "").strip()
    if font_subset:
        preset["font_subset"] = font_subset
    raw_options = str(entry.get("options") or "").strip()
    if raw_options:
        try:
            _apply_options(preset, raw_options)
        except _OptionsError:
            # 存的时候验过一遍，能坏只可能是有人手改了 config：退回默认参数
            return {}, False
    return preset, True


def get_watch():
    """懒加载监视器：一边是配置（config.json 的 watch 段），一边是常驻线程。"""
    global _watch
    if _watch is None:
        with _watch_lock:
            if _watch is None:
                _watch = watch_module.WebWatch(
                    get_config(), get_service, ROOT,
                    preset_resolver=watch_preset)
    return _watch


def start_watch_if_auto() -> None:
    """开机自启：配置里 auto_start 为真且已有监听项时才拉起。"""
    try:
        watcher = get_watch()
        if watcher.auto_start() and watcher.items():
            watcher.start()
    except Exception as exc:            # 自启失败不能挡住服务本身
        logging.warning("watch auto start failed: %s", exc)


# 这些 preset 键由服务端自己塞（上传目录、取消事件、产物命名、源扩展名），
# 用户在「高级参数」里写它们要么无效、要么能把任务指向奇怪的地方，直接拒绝。
_INTERNAL_PRESET_KEYS = frozenset({
    "cancel_event", "upload_dir", "relative_paths", "output_name", "src_ext",
    "target_ext",
})


class _OptionsError(Exception):
    """高级参数的 400：带错误码和占位符，交给调用方统一回给前端。"""

    def __init__(self, code: str, params: dict) -> None:
        super().__init__(code)
        self.code = code
        self.params = params


def _apply_options(preset: dict, raw: str) -> None:
    """把界面「高级参数（JSON）」合并进 preset；非法就抛 _OptionsError。

    规则和命令行 --option 一致：只收标量（字符串/数字/布尔/空），内部键拒绝，
    同名时以界面控件为准——所以调用方在本函数之后才写显式字段。
    """
    text = (raw or "").strip()
    if not text:
        return
    try:
        extra = json.loads(text)
    except ValueError as exc:
        raise _OptionsError("http.options_invalid",
                            {"detail": f"{type(exc).__name__}: {exc}"}) from exc
    if not isinstance(extra, dict):
        raise _OptionsError("http.options_invalid",
                            {"detail": type(extra).__name__})
    banned = _INTERNAL_PRESET_KEYS & {str(key) for key in extra}
    if banned:
        raise _OptionsError("http.options_key_forbidden",
                            {"keys": ", ".join(sorted(banned))})
    preset.update({
        str(key): value for key, value in extra.items()
        if isinstance(value, (str, int, float, bool)) or value is None
    })


def _kind_of(code: str | None) -> str | None:
    """失败类别：只给失败任务，供前端决定提示文案与后续动作。"""
    if not code:
        return None
    from domain.errors import failure_kind

    return failure_kind(code)


def _kind_action(code: str | None, locale: str | None) -> dict | None:
    """类别的「下一步」：跳到哪一页、按钮上写什么。没有动作就返回 None。"""
    from domain.errors import kind_action

    action = kind_action(_kind_of(code))
    if not action:
        return None
    page, key = action
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    label = LOCALE_SERVICE.translate(target, key, None, fallback=None)
    if not label:
        return None
    return {"page": page, "label": label}


def _kind_text(code: str | None, locale: str | None) -> str | None:
    """把类别渲染成当前请求语言的一句话提示；unknown 不给提示。"""
    from domain.errors import KIND_UNKNOWN, kind_message_key

    kind = _kind_of(code)
    if not kind or kind == KIND_UNKNOWN:
        return None
    key = kind_message_key(kind)
    if not key:
        return None
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    return LOCALE_SERVICE.translate(target, key, None, fallback=None)


def _coded_text(code: str, params: dict | None, locale: str | None) -> dict:
    """把「code + params」渲染成当前语言的一句话（note / verify / stage 共用）。"""
    clean = {key: value for key, value in (params or {}).items()
             if isinstance(value, (str, int, float, bool))}
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    text = LOCALE_SERVICE.translate(target, code, clean or None, fallback=None)
    return {"code": code, "text": text or "", "params": clean}


def _stage_text(job, locale: str | None) -> dict | None:
    """执行中的阶段提示：打印这类几十秒没有产出的动作要让人知道卡在哪一步。

    与 note 分开：stage 只在 running 时出现，是「现在在干什么」，不是结论。
    """
    code = getattr(job, "stage_code", None)
    if not code:
        return None
    return _coded_text(code, getattr(job, "stage_params", None), locale)


def _note_text(job, locale: str | None) -> dict | None:
    """成功任务的补充说明：按 code + params 渲染成当前语言的一句话。

    目前只有一种来源——xls 行超上限被自动拆成多张工作表。不本地化的话，
    英文/阿语用户会看到一句中文，所以照样走词条表。
    """
    code = getattr(job, "note_code", None)
    if not code:
        return None
    params = {key: value for key, value in (job.note_params or {}).items()
              if isinstance(value, (str, int, float, bool))}
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    text = LOCALE_SERVICE.translate(target, code, params or None, fallback=None)
    return {
        "code": code,
        "text": text or "",
        "params": params,
    }


def _verify_text(job, locale: str | None) -> dict | None:
    """产物抽检的提示：转成功了但抽检不合格时给一行黄字。

    与 note 分开两路：note 是「产物多了两张表」这类正常说明，
    verify 是「这个文件结构不对」的警告，前端要按警告样式渲染。
    """
    code = getattr(job, "verify_code", None)
    if not code:
        return None
    params = {key: value for key, value in (job.verify_params or {}).items()
              if isinstance(value, (str, int, float, bool))}
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    text = LOCALE_SERVICE.translate(target, code, params or None, fallback=None)
    return {
        "code": code,
        "text": text or "",
        "params": params,
    }


def _duration_of(job) -> float | None:
    """实际耗时（秒）：第一次开始执行到结束，含自动重试的等待。

    口径与 CLI 共用 domain.model.elapsed_seconds，避免两边算法漂移。
    """
    return elapsed_seconds(job.started_at, job.finished_at)


REPORT_LABELS = {
    "title": ("report.title", "批量转换报告"),
    "generated": ("report.generated", "生成时间：{time}"),
    "summary": ("report.summary",
                "共 {total} 个任务：成功 {done}、跳过 {skipped}、失败 {failed}；"
                "总用时 {duration} 秒"),
    "empty": ("report.empty", "这一批没有任务。"),
    "col_source": ("report.col_source", "源文件"),
    "col_target": ("report.col_target", "目标"),
    "col_status": ("report.col_status", "状态"),
    "col_output": ("report.col_output", "产物"),
    "col_duration": ("report.col_duration", "用时"),
    "col_detail": ("report.col_detail", "说明"),
    "status_done": ("report.status_done", "成功"),
    "status_skipped": ("report.status_skipped", "跳过"),
    "status_failed": ("report.status_failed", "失败"),
    "status_canceled": ("report.status_canceled", "未完成"),
}


def report_labels(locale: str | None) -> dict:
    """报告的表头与统计句：与界面同语言，缺词条时退回中文。"""
    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    return {
        name: LOCALE_SERVICE.translate(target, key, None, fallback=fallback) or fallback
        for name, (key, fallback) in REPORT_LABELS.items()
    }


def _history_report(limit: int, locale: str | None, *, status: str = "",
                    target: str = "", q: str = "") -> Report:
    """把历史记录拍成一份批量报告（新的在前，与历史页顺序一致）。

    status/target/q 三个筛选是「按你眼下看到的那批导出」：历史页点「只看失败」
    再导出，拿到的就该是失败那些，而不是全量 200 条。
    """
    from infrastructure.report import Report, row_from_job

    status = (status or "").strip().lower()
    target = (target or "").strip().lower().lstrip(".")
    needle = (q or "").strip().lower()
    rows = []
    # 先取一个大样本再筛：筛完再截 limit，才符合「导出我看到的那批」的直觉
    scan = max(limit, 200)
    for jid, job in get_service().history(scan):
        detail = ""
        if job.status == "failed":
            detail = localized_job_error(job, locale)
        elif getattr(job, "note_code", None):
            detail = (_note_text(job, locale) or {}).get("text", "")
        row = row_from_job(jid, job, detail)
        # 跳过（同名不覆盖）在历史页算「完成」，报告里 kind 是 skipped：
        # 只想看完成时把两种都留下，和界面上看到的一致
        if status == "done" and row.kind not in ("done", "skipped"):
            continue
        if status == "failed" and row.kind != "failed":
            continue
        if target and (row.target or "").lower() != target:
            continue
        if needle:
            hay = " ".join([row.source or "", row.target or "",
                            row.output or "", detail or ""]).lower()
            if needle not in hay:
                continue
        rows.append(row)
        if len(rows) >= limit:
            break
    return Report(rows=rows)



# 引擎探针冷启动实测要 8 秒（各可选附加包都要 import 一遍），暖了也要 0.7 秒，
# 所以它只能待在后台线程里；请求线程最多读一眼缓存，永远不阻塞。
_ENGINE_SNAPSHOT: tuple[float, str] = (0.0, "")
_ENGINE_LOCK = threading.Lock()
_ENGINE_PROBING = False
_ENGINE_TTL = 300.0


def _probe_engines() -> str:
    """真正跑一次探针：全就位给 ok，否则给 missing:id,id。"""
    try:
        missing = [str(row.get("id") or "?")
                   for row in engine_status_cached(fresh=True) if not row.get("ready")]
        return "ok" if not missing else "missing:" + ",".join(missing)
    except Exception:      # 探针自己出错不能拖垮诊断
        return "unknown"


def _refresh_engines(*, blocking: bool = False) -> str:
    """刷新引擎摘要；默认丢给后台线程，blocking=True 只给测试与启动预热用。"""
    global _ENGINE_SNAPSHOT, _ENGINE_PROBING
    if blocking:
        text = _probe_engines()
        _ENGINE_SNAPSHOT = (time.time(), text)
        return text
    with _ENGINE_LOCK:
        if _ENGINE_PROBING:
            return _ENGINE_SNAPSHOT[1] or "pending"
        _ENGINE_PROBING = True

    def work() -> None:
        global _ENGINE_SNAPSHOT, _ENGINE_PROBING
        try:
            text = _probe_engines()
        finally:
            _ENGINE_PROBING = False
        _ENGINE_SNAPSHOT = (time.time(), text)

    threading.Thread(target=work, name="engine-probe", daemon=True).start()
    return _ENGINE_SNAPSHOT[1] or "pending"


def _engines_summary() -> str:
    """诊断串里的引擎摘要：ok / missing:id,id / pending / unknown。

    缓存 5 分钟；过期就后台刷新并先返回旧值（没有旧值则 pending）。用户刚装完
    引擎最多等 5 分钟或重启，比让每个失败任务的轮询卡 0.7-8 秒划算得多。
    """
    stamp, cached = _ENGINE_SNAPSHOT
    if cached and time.time() - stamp < _ENGINE_TTL:
        return cached
    return _refresh_engines()


_TYPICAL_MIN_SAMPLES = 3


def _typical_duration(svc, job_id: str, job) -> dict | None:
    """同目标格式的历史中位数：让「用时 12.4 秒」有个参照。

    只拿成功任务当样本，且至少 3 个才给——两个样本的「中位数」其实是平均值，
    比不给更误导。当前任务自己排除在外，否则一次慢转换会抬高自己的基准。
    """
    own = elapsed_seconds(getattr(job, "started_at", None),
                          getattr(job, "finished_at", None))
    if job.status != "done" or not own:
        return None
    target = job.target_format.ext
    seconds: list[float] = []
    try:
        history = svc.history(200)
    except Exception:        # 历史不可用不该影响任务视图
        return None
    for other_id, other in history:
        if other_id == job_id or other.status != "done":
            continue
        if other.target_format.ext != target:
            continue
        took = elapsed_seconds(getattr(other, "started_at", None),
                               getattr(other, "finished_at", None))
        if took and took > 0:
            seconds.append(float(took))
    if len(seconds) < _TYPICAL_MIN_SAMPLES:
        return None
    median = round(statistics.median(seconds), 2)
    ratio = round(own / median, 1) if median > 0 else None
    return {"median": median, "count": len(seconds), "target": target,
            "ratio": ratio}


def _diagnostics(job_id: str, job) -> str:
    """失败任务的一句话诊断：用户贴回来就能定位到码、参数与版本。

    保持 ASCII 键值、单行，方便贴进 issue、聊天和日志检索；只有失败任务才给。
    """
    import platform as _platform

    params = json.dumps(dict(job.error_params or {}), ensure_ascii=False,
                        sort_keys=True, separators=(",", ":"))
    suffix = job.primary_source.suffix.lstrip(".").lower() or "?"
    return " ".join([
        f"job={job_id}",
        f"v={__version__}",
        f"src={suffix}",
        f"target={job.target_format.ext}",
        f"code={job.error_code or '-'}",
        f"kind={_kind_of(job.error_code) or 'unknown'}",
        f"params={params}",
        f"attempt={job.attempt}/{job.max_attempts}",
        f"locale={job.language}",
        f"os={_platform.system()}",
        f"engines={_engines_summary()}",
    ])


def _history_stats(items: list[dict], locale: str | None) -> dict:
    """历史页顶部汇总：成功/失败、失败类别分布、最高频错误码。

    只统计本次返回的条目（受 limit 限制），不落盘——历史本身是内存里最近若干
    条，为了统计再存一份持久化只是多一个要清理的状态。类别标签由服务端渲染，
    前端不做 key 拼接，免得漏翻。
    """
    from domain.errors import kind_label_key

    target = LOCALE_SERVICE.normalize(locale) if locale else LOCALE_SERVICE.default
    done = sum(1 for it in items if it.get("status") == "done")
    failed = [it for it in items if it.get("status") == "failed"]
    kinds: dict[str, int] = {}
    codes: dict[str, int] = {}
    code_text: dict[str, str] = {}
    for it in failed:
        kind = it.get("error_kind") or "unknown"
        kinds[kind] = kinds.get(kind, 0) + 1
        code = it.get("error_code")
        if code:
            codes[code] = codes.get(code, 0) + 1
            # 同一错误码的文案可能带不同参数（「页码超出范围：9」），取第一条足够做代表
            code_text.setdefault(code, it.get("error") or code)
    kind_rows = []
    for kind, count in sorted(kinds.items(), key=lambda kv: (-kv[1], kv[0])):
        key = kind_label_key(kind)
        label = (LOCALE_SERVICE.translate(target, key, None, fallback=None)
                 if key else None)
        kind_rows.append({"kind": kind, "label": label or kind, "count": count})
    top = sorted(codes.items(), key=lambda kv: (-kv[1], kv[0]))[:3]
    return {
        "total": len(items),
        "done": done,
        "failed": len(failed),
        "kinds": kind_rows,
        "top_codes": [{"code": code, "count": count, "text": code_text[code]}
                      for code, count in top],
    }


def localized_job_error(job, locale: str | None) -> str | None:
    """按请求语言渲染任务错误；没有错误码时保留引擎原始兜底文案。

    默认语言直接用引擎原文：引擎那句话往往比通用词条更具体（「页码超出范围：
    9（源共 3 页）」vs「指定的页码超出文档范围。」），翻成默认语言只会丢信息。
    其它语言才走词条重画。
    """
    if job.status != "failed" or not job.error:
        return None
    target = LOCALE_SERVICE.normalize(locale) if locale else None
    if job.error_code and target and target != LOCALE_SERVICE.default:
        return LOCALE_SERVICE.translate(target, job.error_code,
                                        job.error_params, fallback=job.error)
    return job.error


def job_view(svc, job_id: str, locale: str | None = None) -> dict | None:
    """把内部 Job 转成接口视图：进度统一为 0-100 百分比，产物只暴露文件名。"""
    job = svc.status(job_id)
    if job is None:
        return None
    status = job.status
    # 音视频引擎内部用 0..1 小数更新 job.progress，这里统一换算成百分比
    raw = job.progress or 0.0
    percent = raw * 100 if raw <= 1 else raw
    if status == "done":
        percent = 100.0
    elif status == "pending":
        percent = 0.0
    out = job.output
    error = localized_job_error(job, locale)
    return {
        "job_id": job_id,
        "status": status,
        # 目标格式也回给调用方：--json 与同格式耗时基准都要靠它
        "target": job.target_format.ext,
        "progress": round(max(0.0, min(100.0, percent)), 1),
        # 执行中的阶段提示（服务端按 code 本地化）：打印排版要几十秒，得让人知道在等什么
        "stage": (_stage_text(job, locale) if status == "running" else None),
        "output": out.name if out is not None else None,
        "output_path": output_path_of(job),
        "is_dir": bool(out is not None and out.is_dir()),
        "error": error,
        "error_code": job.error_code if status == "failed" else None,
        "error_params": dict(job.error_params) if status == "failed" and job.error_params else None,
        # 成功任务的补充说明（如 xls 被拆成多张表）：失败任务本来就有 error，不给 note
        "note": _note_text(job, locale) if status == "done" else None,
        # 产物抽检：只有「转换成功但结构不对」时才出现，独立于 note
        "verify": _verify_text(job, locale) if status == "done" else None,
        "error_kind": _kind_of(job.error_code) if status == "failed" else None,
        "error_kind_text": (_kind_text(job.error_code, locale)
                            if status == "failed" else None),
        "error_action": (_kind_action(job.error_code, locale)
                         if status == "failed" else None),
        # 耗时：结束任务才有；排队时间不计，自动重试的等待计入
        "duration": _duration_of(job),
        # 同格式历史中位数：只有成功、样本足够、且有耗时的时候才给
        "typical": _typical_duration(svc, job_id, job),
        # 诊断串：失败时给一行可直接粘贴的键值，成功任务没有
        "diagnostics": (_diagnostics(job_id, job)
                        if status == "failed" else None),
        "canceled": (status == "failed" and (
            job.error_code == "common.canceled" or job.error == "已取消")),
        # 服务端自动重试：attempt 为当前第几次执行，retrying 只在重试等待/执行中为 True
        "attempt": job.attempt,
        "max_attempts": job.max_attempts,
        "retrying": status == "running" and (job.attempt > 1 or bool(job.error)),
        # 排队中的任务任何域都能撤（撤掉就整个不跑）；已经在跑的只有音视频能中断，
        # 文档类通常秒级完成，不再为它做「中途打断」的假按钮。
        "cancelable": status in ("pending", "running") and (
            status == "pending" or job.target_format.category == MEDIA),
    }


class _UploadTooLarge(Exception):
    """上传体积超过上限。"""


class _RequestError(ValueError):
    """JSON 请求体校验失败，带可本地化的错误码。"""

    def __init__(self, code: str, fallback: str,
                 params: dict | None = None) -> None:
        super().__init__(fallback)
        self.code = code
        self.params = params or {}


class _LimitedReader:
    """按 Content-Length 限长读取：避免最后一次 read 等满缓冲区导致死锁。"""

    def __init__(self, fh, length: int) -> None:
        self._fh = fh
        self._remaining = max(length, 0)

    def read(self, size: int = -1) -> bytes:
        if self._remaining <= 0:
            return b""
        if size is None or size < 0:
            size = self._remaining
        size = min(size, self._remaining)
        data = self._fh.read(size)
        self._remaining -= len(data)
        return data


_FORBIDDEN_NAME_CHARS = set('<>:"/\\|?*')


def _disposition_value(text: str, key: str) -> str | None:
    """取 Content-Disposition 里某个参数的值：带引号、不带引号都认。

    `key="filename"` 不会误吃 `filename*=`（中间那个 `*` 不在 `\\s*=` 里）；
    `name` 也不会误吃 `filename=`（词边界已挡住）。
    """
    import re

    quoted = re.search(rf'(?<![\w*-]){re.escape(key)}\s*=\s*"([^"]*)"', text)
    if quoted:
        return quoted.group(1)
    plain = re.search(rf'(?<![\w*-]){re.escape(key)}\s*=\s*([^;\r\n]*)', text)
    if plain:
        return plain.group(1).strip().strip('"')
    return None


def _sanitize_segment(part: str) -> str:
    """落盘文件名片段：Windows 不允许的字符换成下划线，首尾空格与点去掉。

    浏览器给的文件名一般干净，但非浏览器客户端会带 `?`、`:` 之类；
    不改就会在写盘时炸成 Invalid argument（历史上就撞到过）。
    """
    cleaned = "".join("_" if (ch in _FORBIDDEN_NAME_CHARS or ord(ch) < 32) else ch
                      for ch in part).strip(" .")
    return cleaned or "file"


def _decode_rfc2047(text: str) -> str:
    """把 `=?utf-8?B?...?=` 这类编码词还原成原文；解不开就原样返回。"""
    import email.header

    try:
        chunks = email.header.decode_header(text)
    except Exception:
        return text
    out: list[str] = []
    for body, charset in chunks:
        if isinstance(body, bytes):
            out.append(body.decode(charset or "utf-8", "replace"))
        else:
            out.append(body)
    decoded = "".join(out).strip()
    return decoded or text


class _MultipartReader:
    """边读边写的 multipart 解析器。
    内存里只保留一个 64KB 的 chunk 加上分隔符长度，不会把整个上传读进来；
    文件内容直接写进目标文件，字段值才留在内存（有 64KB 上限）。
    """

    CHUNK = 64 * 1024

    def __init__(self, fh, boundary: bytes, limit: int) -> None:
        self._fh = fh
        self._delim = b"--" + boundary
        self._limit = limit
        self._buf = b""
        self._eof = False
        self._read = 0

    # ---- 缓冲 ----
    def _fill(self) -> None:
        data = self._fh.read(self.CHUNK)
        if not data:
            self._eof = True
            return
        self._read += len(data)
        if self._read > self._limit:
            raise _UploadTooLarge
        self._buf += data

    def peek(self, n: int) -> bytes:
        while len(self._buf) < n and not self._eof:
            self._fill()
        return self._buf[:n]

    def consume(self, n: int) -> None:
        while len(self._buf) < n and not self._eof:
            self._fill()
        self._buf = self._buf[n:]

    def _scan(self, marker: bytes, sink) -> bool:
        """把 marker 之前的内容逐块交给 sink，并消费掉 marker。"""
        keep = len(marker) - 1
        while True:
            idx = self._buf.find(marker)
            if idx >= 0:
                if sink is not None and idx:
                    sink(self._buf[:idx])
                self._buf = self._buf[idx + len(marker):]
                return True
            safe = len(self._buf) - keep
            if safe > 0:
                if sink is not None:
                    sink(self._buf[:safe])
                self._buf = self._buf[safe:]
            if self._eof:
                return False
            self._fill()

    # ---- 语义 ----
    def skip_to_first_boundary(self) -> bool:
        return self._scan(self._delim, None)

    def read_headers(self, max_bytes: int = 64 * 1024) -> bytes:
        marker = b"\r\n\r\n"
        acc = bytearray()
        while True:
            idx = self._buf.find(marker)
            if idx >= 0:
                acc += self._buf[:idx]
                self._buf = self._buf[idx + len(marker):]
                return bytes(acc)
            safe = len(self._buf) - (len(marker) - 1)
            if safe > 0:
                acc += self._buf[:safe]
                self._buf = self._buf[safe:]
            if len(acc) > max_bytes:
                raise ValueError("请求头过大")
            if self._eof:
                raise ValueError("上传数据不完整")
            self._fill()

    def stream_to_file(self, path: Path) -> None:
        with open(path, "wb") as fh:
            ok = self._scan(b"\r\n" + self._delim, fh.write)
        if not ok:
            raise ValueError("上传数据不完整")

    def read_field(self, max_bytes: int = 64 * 1024) -> bytes:
        chunks: list[bytes] = []
        size = 0

        def sink(data: bytes) -> None:
            nonlocal size
            size += len(data)
            if size > max_bytes:
                raise ValueError("表单字段过大")
            chunks.append(data)

        if not self._scan(b"\r\n" + self._delim, sink):
            raise ValueError("上传数据不完整")
        return b"".join(chunks).rstrip(b"\r\n")


class APIHandler(BaseHTTPRequestHandler):
    locale = LOCALE_SERVICE.default

    def log_message(self, fmt, *args):
        # 静默访问日志，避免刷屏
        pass

    def handle_one_request(self):
        """读请求行/头这一步也要兜住「客户端先走了」。

        BaseHTTPRequestHandler 只捕 socket.timeout，连接被 RST（手机切走、
        关标签页、上传到一半断网）时会在 rfile.readline 抛 ConnectionResetError，
        一路冒到 socketserver 的 handle_error，打一整屏 traceback——日志被刷，
        看起来像服务端出了故障，其实只是对方先挂了。
        """
        try:
            super().handle_one_request()
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            self.close_connection = True

    def _pick_locale(self) -> str:
        """按 查询参数 > X-Omni-Locale > Accept-Language 的顺序取请求语言。"""
        qs = parse_qs(urlparse(self.path).query)
        candidates: list[str] = []
        candidates.extend(qs.get("lang", []))
        candidates.extend(self.headers.get_all("X-Omni-Locale") or [])
        for header in self.headers.get_all("Accept-Language") or []:
            candidates.extend(part.split(";", 1)[0].strip()
                              for part in header.split(","))
        for raw in candidates:
            code = LOCALE_SERVICE.normalize(raw)
            if code:
                return code
        return LOCALE_SERVICE.default

    def _t(self, key: str, params: dict | None = None,
           fallback: str | None = None) -> str:
        return LOCALE_SERVICE.translate(self.locale, key, params,
                                        fallback=fallback)

    def _err(self, status: int, code: str, params: dict | None = None,
             fallback: str | None = None) -> None:
        """统一的本地化错误响应；error_code 供客户端二次翻译/判断。"""
        clean = {
            key: value if isinstance(value, (str, int, float, bool))
            else str(value)
            for key, value in (params or {}).items()
        }
        payload: dict = {
            "error": self._t(code, clean, fallback=fallback or code),
            "error_code": code,
        }
        if clean:
            payload["error_params"] = clean
        self._json(status, payload)

    def _send(self, status: int, body: bytes, content_type: str,
              extra_headers: dict | None = None) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            for key, value in (extra_headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
            # 浏览器刷新/关标签/手机切走时连接已经断了（Windows 上是 WinError 10053/10054）。
            # 写响应失败只是客户端先走了：静默结束本请求，别让 socketserver 打一整屏
            # traceback。头也可能在 end_headers() 就写不出去，所以整段一起兜。
            self.close_connection = True

    def _drain_body(self, length: int, cap: int = 16 * 1024 * 1024) -> None:
        """拒收请求时先把已声明的请求体读掉。

        不读就回包再关连接，客户端往往还没读到响应就先收到 RST
        （ConnectionAbortedError / 浏览器报网络错误），用户看到的不是
        「超过上限」而是一句失败的连接。读掉再回，413 才能稳定送达；
        超过 cap 的部分不读——大文件不值得为了一句提示全吞下去。
        """
        remaining = min(max(0, length), cap)
        while remaining > 0:
            chunk = self.rfile.read(min(65536, remaining))
            if not chunk:
                return
            remaining -= len(chunk)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, json.dumps(data, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _serve_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._err(404, "http.not_found")
            return
        self._send(200, path.read_bytes(), content_type)

    # 首页引用的四个前端文件带着 `?v=<mtime>`：桌面壳（WebView2）与手机浏览器的缓存
    # 策略不受我们控制，改了 app.js 却拿到旧副本就是「按钮在、点了没反应」这类怪事。
    # 版本参数跟着文件修改时间走，文件一改 URL 就变，旧缓存自然失效。
    _VERSIONED_ASSETS = ("/app.css", "/skins.css", "/i18n.js", "/app.js")

    def _serve_index(self) -> None:
        path = WEB_DIR / "index.html"
        if not path.exists():
            self._err(404, "http.not_found")
            return
        html = path.read_text(encoding="utf-8")
        for rel in self._VERSIONED_ASSETS:
            asset = WEB_DIR / rel.lstrip("/")
            try:
                stamp = int(asset.stat().st_mtime)
            except OSError:
                continue
            html = html.replace(f'"{rel}"', f'"{rel}?v={stamp}"')
        self._send(200, html.encode("utf-8"), "text/html; charset=utf-8")

    def _serve_brand(self, name: str) -> None:
        """发品牌图：名字必须命中白名单，所以 `../` 与目录枚举天然无效。

        文件缺失时回 204 而不是 404：favicon 是浏览器自动请求的，
        缺图不该在控制台刷红，也不该让页面的图标链变成错误请求。
        """
        content_type = BRAND_FILES.get(name)
        if content_type is None:
            self._err(404, "http.not_found")
            return
        for root in BRAND_DIRS:
            path = root / name
            if path.is_file():
                self._send(200, path.read_bytes(), content_type)
                return
        self._send(204, b"", content_type)

    def _serve_locale(self, rel: str) -> None:
        """只开放已注册语言包的 ui.json / messages.json，不接受任意路径。"""
        parts = rel.split("/")
        if len(parts) != 2 or parts[1] not in ("ui.json", "messages.json"):
            self._err(404, "http.not_found")
            return
        code = LOCALE_SERVICE.normalize(parts[0])
        if code is None:
            self._err(404, "http.not_found")
            return
        for root in (EXTERNAL_LOCALES_DIR, LOCALES_DIR):
            path = root / code / parts[1]
            if path.is_file():
                self._serve_file(path, "application/json; charset=utf-8")
                return
        self._err(404, "http.not_found")

    def do_GET(self) -> None:
        self.locale = self._pick_locale()
        if not self._same_origin():
            self._err(403, "http.cross_origin")
            return
        parsed = urlparse(self.path)
        route = parsed.path
        if not self._lan_gate(route, "GET"):
            return

        if route == "/":
            self._serve_index()
        elif route == "/favicon.ico":
            self._serve_brand("logo.ico")      # 缺文件时回 204，浏览器不会反复重试
        elif route.startswith("/brand/"):
            self._serve_brand(route.removeprefix("/brand/"))
        elif route == "/app.css":
            self._serve_file(WEB_DIR / "app.css", "text/css; charset=utf-8")
        elif route == "/skins.css":
            # 皮肤表：换肤只换这一层，前端按下拉的 data-skin 生效
            self._serve_file(WEB_DIR / "skins.css", "text/css; charset=utf-8")
        elif route == "/app.js":
            self._serve_file(WEB_DIR / "app.js", "application/javascript; charset=utf-8")
        elif route == "/i18n.js":
            self._serve_file(WEB_DIR / "i18n.js", "application/javascript; charset=utf-8")
        elif route.startswith("/locales/"):
            self._serve_locale(route.removeprefix("/locales/"))
        elif route == "/api/locales":
            self._json(200, LOCALE_SERVICE.registry_payload())
        elif route == "/api/locales/catalog":
            self._api_locale_catalog()
        elif route == "/api/targets":
            self._api_targets(parsed.query)
        elif route == "/api/printers":
            self._api_printers(parsed.query)
        elif route == "/api/auto-rules":
            # 「按类型自动」的规则真源在 application/auto_dispatch.py，命令行与网页共用
            self._json(200, {"rules": auto_dispatch.rules_payload()})
        elif route == "/api/history":
            self._api_history(parsed.query)
        elif route == "/api/history/report":
            self._api_history_report(parsed.query)
        elif route == "/api/presets":
            self._json(200, {"presets": get_config().get("presets", [])})
        elif route == "/api/settings":
            self._json(200, settings_view())
        elif route == "/api/watch":
            self._api_watch_view()
        elif route == "/api/fonts":
            self._json(200, {
                "catalog": fontpack.catalog_view(),
                "decisions": font_decisions(),
            })
        elif route == "/api/fonts/install/progress":
            with _FONT_INSTALL_LOCK:
                self._json(200, dict(FONT_INSTALL_STATE))
        elif route == "/api/engines/install":
            engine_id = parse_qs(parsed.query).get("id", [""])[0]
            status = engine_manager(engine_id).status()
            if status.get("ready"):
                # 装完了：让 /api/settings 里那条「缺失」的缓存结论立刻作废。
                note_engine_ready(engine_id)
            self._json(200, status)
        elif route == "/api/update/check":
            self._api_update_check(parsed.query)
        elif route == "/api/update/status":
            self._api_update_status()
        elif route == "/api/update/download/progress":
            self._api_update_download_progress()
        elif route == "/api/update/file":
            self._api_update_file(parsed.query)
        elif route == "/api/download":
            self._api_download(parsed.query)
        elif route == "/api/preview/meta":
            self._api_preview_meta(parsed.query)
        elif route == "/api/preview/page":
            self._api_preview_page(parsed.query)
        elif route == "/api/preview/pages":
            self._api_preview_pages(parsed.query)
        elif route == "/api/preview/layer":
            self._api_preview_layer(parsed.query)
        elif route == "/api/preview/search":
            self._api_preview_search(parsed.query)
        elif route == "/api/preview/export-text":
            self._api_preview_export_text(parsed.query)
        elif route == "/api/preview":
            self._api_preview_text(parsed.query)
        elif route == "/api/share":
            self._api_share(parsed.query)
        elif route == "/api/lan":
            self._api_lan_view()
        elif route == "/api/lan/qr.png":
            png = lan.qr_png(lan.pair_url(self.server.server_address[1]), scale=8)
            if png:
                self._send(200, png, "image/png")
            else:
                self._err(404, "http.not_found")
        elif route == "/api/job":
            self._api_job(parsed.query)
        elif route == "/api/jobs":
            self._api_jobs(parsed.query)
        else:
            self._err(404, "http.unknown_route")

    def _api_targets(self, query: str) -> None:
        """根据扩展名查询真实支持的目标格式（来自注册表，不硬编码）。

        关键：只返回后端真正有转换器能处理的格式，绝不承诺没有的能力。
        """
        qs = parse_qs(query)
        ext = qs.get("ext", [""])[0].lower().lstrip(".")

        svc = get_service()
        # 文件夹（ext=dir）只能压缩：用非归档类别查询注册表，得到压缩域全部输出格式；
        # 普通文件用探测器扩展名兜底表；多文件且首文件未知（如两个 .txt）也可压缩
        is_folder = ext in ("dir", "folder")
        if is_folder:
            src = Format("dir", "folder")
        else:
            src = svc.detector.EXT_MAP.get(ext)
            if src is None:
                # 未知扩展名不等于"不支持"：压缩对任何文件都成立，
                # 所以至少把压缩域的输出给出来（和 CLI targets 保持一致）
                src = Format(ext or "file", "unknown")

        # 真实查询注册表：这个源格式能转成什么（含多跳中转目标）
        fmt_targets = svc.targets_for_format(src)
        # 压缩对所有普通文件都成立；不再按 count 隐藏，否则单文件的 gz/xz/bz2
        # 和 zip/7z 在网页端永远选不到。
        targets = [t.ext for t in fmt_targets]
        # 分组元数据：类别来自注册表，格式与工具按 id 形状区分——扩展名不可能带连字符，
        # 带连字符的是 pdf-split / zip-split 这类伪操作（产物是目录或必须带参数）。
        # 这里只透传注册表事实并去重，不硬编码任何扩展名，前端据此分组与置顶。
        items: list[dict[str, object]] = []
        seen_ext: set[str] = set()
        for fmt in fmt_targets:
            key = str(fmt.ext).lower()
            if key in seen_ext:
                continue
            seen_ext.add(key)
            items.append({
                "ext": fmt.ext,
                "category": fmt.category,
                "tool": "-" in str(fmt.ext),
            })
        self._json(200, {
            "targets": sorted(set(targets)),
            "items": items,
            "category": "folder" if is_folder else src.category,
            "reason": None if targets else self._t("http.no_targets"),
        })

    def _api_printers(self, query: str) -> None:
        """本机打印机列表（打印目标的打印机下拉用）。

        `?refresh=1` 强制重扫——用户刚在系统里加了打印机，不想等 60 秒缓存过期。
        没有打印机不是错误：返回空列表 + available=false，界面显示「没有可用打印机」。
        """
        qs = parse_qs(query)
        refresh = qs.get("refresh", [""])[0] in ("1", "true", "yes")
        rows = printing_module.list_printers(refresh=refresh)
        self._json(200, {
            "printers": rows,
            "default": printing_module.default_printer(rows) if rows else "",
            "available": printing_module.available(),
        })

    def _api_jobs(self, query: str) -> None:
        """刷新页面后重建任务队列：没结束的 + 最近一小段已结束的。

        页面本身不落任何存储（不往 localStorage 写任务），所以刷新即失忆。
        但任务是服务端在跑的，这里把「还在跑」和「刚跑完还没取件」的照 job_view
        发回去，前端按同样的卡片重挂一遍，进度、取消、下载都不丢。
        """
        qs = parse_qs(query)
        try:
            recent = float(qs.get("recent", ["600"])[0])
        except (TypeError, ValueError):
            recent = 600.0
        recent = max(0.0, min(recent, 86400.0))
        svc = get_service()
        jobs = []
        for jid, job in svc.queue.restore(recent_seconds=recent):
            view = job_view(svc, jid, self.locale)
            if view is None:
                continue
            sources = getattr(job, "sources", None) or []
            view["filename"] = Path(sources[0]).name if sources else ""
            jobs.append(view)
        self._json(200, {"jobs": jobs, "count": len(jobs)})

    def _api_job(self, query: str) -> None:
        """查询任务实时状态：直接读共享服务里的 Job，进度是活的。"""
        qs = parse_qs(query)
        jid = qs.get("id", [""])[0]
        view = job_view(get_service(), jid, self.locale) if jid else None
        if view is None:
            self._err(404, "http.unknown_job")
        else:
            self._json(200, view)

    def _api_reveal(self) -> None:
        """在文件管理器里定位产物：优先按 job_id（只认任务自己的产物）。

        带 path 的写法留给「我配置的输出目录」这类没有 job 的场景，但仍然
        必须落在允许的输出根之下——否则本地网页里任何脚本都能借这个接口
        把任意目录拉起来。

        job_id 只活在本次进程里，而历史记录跨进程存在：服务重启后前端手里
        的任务号已经查不到任务了，这时若请求同时带了持久化的 path，就退到
        path 继续打开，不要拿「任务不存在」把用户挡在门外。
        """
        try:
            data = self._read_json(limit=8 * 1024)
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        job_id = str(data.get("job_id") or "").strip()
        raw_path = str(data.get("path") or "").strip()
        if not job_id and not raw_path:
            self._err(400, "http.reveal_target_missing")
            return
        target: Path | None = None
        if job_id:
            job = get_service().status(job_id)
            if job is not None and job.output:
                target = Path(job.output)
            elif not raw_path:
                if job is None:
                    self._err(404, "http.unknown_job")
                else:
                    self._err(409, "http.reveal_no_output")
                return
        if target is None:
            target = Path(raw_path)
        if not target.exists():
            self._err(404, "http.reveal_missing", {"detail": str(target)})
            return
        if not _under_roots(target, output_roots()):
            self._err(403, "http.reveal_forbidden")
            return
        try:
            opened = open_in_file_manager(target)
        except RevealError as exc:
            self._err(409, "http.reveal_failed", {"detail": exc},
                      fallback=str(exc))
            return
        self._json(200, {"ok": True, "path": str(target),
                         "opened": str(opened)})

    def _api_clear_cache(self) -> None:
        """清缓存：只清可重建的目录，产物和已装语言包一个都不碰。"""
        result = cache_cleanup()
        self._json(200, {"ok": True, **result, "housekeeping": housekeeping_view(refresh=True)})

    def _api_clear_retry_cache(self) -> None:
        """只清「失败任务的重试副本」这一块；真要清全部缓存走 clear-cache。

        不在这里顺手重算 housekeeping：那一步要把 .runtime/temp 与下载目录整个走一遍，
        用户点一下按钮等十几秒不值当。体量交给后台重算，这里只回清掉多少。
        """
        result = retry_cache_cleanup()
        self._json(200, {"ok": True, **result, "retry": retry_cache_view()})

    def _api_clear_history(self) -> None:
        """清空转换历史（磁盘那份）；本次运行的任务列表还在内存里，不受影响。"""
        result = history_cleanup()
        self._json(200, {"ok": True, **result, "housekeeping": housekeeping_view(refresh=True)})

    def _api_pick_output_dir(self, query: str = "") -> None:
        """弹系统目录选择框，只回选中的路径，不落盘（保存仍走 /api/settings）。

        tkinter 必须在自己的线程里建/毁窗口，而 HTTP 处理线程不能被窗口
        事件循环占住，所以起一个短命线程并在本线程 join。没有图形环境
        （Linux 无 DISPLAY、缺少 tkinter）时给可读原因，让前端退回手填。
        """
        import threading

        # `?title=` 让别的页面借用同一个对话框（如「选择要监视的文件夹」），
        # 标题长度截断，避免被塞进奇怪的长串。
        custom_title = (parse_qs(query).get("title", [""])[0] or "").strip()[:40]
        result: dict[str, str] = {}

        def ask() -> None:
            try:
                import tkinter as tk
                from tkinter import filedialog

                root = tk.Tk()
                root.withdraw()
                try:
                    root.attributes("-topmost", True)
                except tk.TclError:
                    pass
                chosen = filedialog.askdirectory(
                    title=custom_title or self._t("settings.pickDirTitle",
                                                   fallback="选择输出目录"),
                    initialdir=str(output_root()),
                    mustexist=True)
                root.destroy()
                result["path"] = chosen or ""
            except Exception as exc:  # noqa: BLE001 - tk 的异常类型很杂
                result["error"] = f"{type(exc).__name__}: {exc}"

        thread = threading.Thread(target=ask, name="pick-output-dir",
                                  daemon=True)
        thread.start()
        thread.join(timeout=300)
        if thread.is_alive():
            self._err(409, "http.pick_dir_timeout")
            return
        if result.get("error"):
            self._err(409, "http.pick_dir_failed",
                      {"detail": result["error"]},
                      fallback=f"无法打开目录选择框：{result['error']}")
            return
        chosen = result.get("path", "")
        self._json(200, {"ok": bool(chosen), "path": chosen,
                         "output_dir": str(output_root())})

    def _api_cancel(self, query: str) -> None:
        """请求取消任务：置位 cancel_event，引擎读到后终止子进程并清理半成品。"""
        qs = parse_qs(query)
        jid = qs.get("id", [""])[0]
        svc = get_service()
        job = svc.status(jid) if jid else None
        if job is None:
            self._err(404, "http.unknown_job")
            return
        if job.status in ("done", "failed"):
            self._json(200, {"job_id": jid, "canceled": False,
                             "reason": self._t("http.job_finished")})
            return
        event = job.preset.get("cancel_event") if isinstance(job.preset, dict) else None
        if event is None:
            self._json(200, {"job_id": jid, "canceled": False,
                             "reason": self._t("http.cancel_unsupported")})
            return
        if job.status == "running" and job.target_format.category != MEDIA:
            # 已经在跑的文档任务没有中断点，说了算「取消成功」会骗人
            self._json(200, {"job_id": jid, "canceled": False,
                             "reason": self._t("http.cancel_too_late")})
            return
        event.set()
        self._json(200, {"job_id": jid, "canceled": True,
                         "reason": self._t("http.cancel_requested")})

    def _api_retry(self, query: str) -> None:
        """重跑失败任务：只接受失败状态，且源临时文件必须还在。"""
        qs = parse_qs(query)
        job_id = (qs.get("id", [""])[0] or "").strip()
        if not job_id:
            self._err(400, "http.missing_job_id")
            return
        svc = get_service()
        old = svc.status(job_id)
        if old is None:
            self._err(404, "http.unknown_job")
            return
        if old.status != "failed":
            self._err(409, "http.only_failed_retry")
            return
        raw = old.preset.get("upload_dir") if isinstance(old.preset, dict) else None
        _cancel_retry_timer(raw)   # 重试期间不要让缓存清理撞上新任务
        try:
            new_id, error, code, params = svc.retry_detail(job_id)
        except Exception:          # noqa: BLE001 - 重试炸了也得把缓存租约还回去
            logging.exception("重试任务失败")
            if raw:
                _schedule_retry_cleanup(raw)
            self._err(500, "http.retry_failed", {}, fallback="重试失败")
            return
        if error or not new_id:
            if raw:
                _schedule_retry_cleanup(raw)
            self._err(409, code or "http.retry_failed", params,
                      fallback=error or "重试失败")
            return
        view = job_view(svc, new_id, self.locale)
        self._json(200, view or {"job_id": new_id, "status": "pending"})

    def _api_history_delete(self) -> None:
        """删掉点名的几条历史记录：只删记录，产物文件一个都不动。

        命令行 `history --delete` 的界面入口。以前网页这边只有「全部清空」，
        想删两条混进来的样张得把想留的一起清掉；命令行先有了，界面没有，
        同一个动作换个入口就做不到 —— 这里补上，并且走同一个 HistoryStore.remove，
        免得两处对「删掉了什么」口径不一。
        """
        try:
            raw = self._read_json(limit=32 * 1024)
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError):
            self._err(400, "http.request_parse_failed")
            return
        ids = raw.get("job_ids")
        if not isinstance(ids, list) or not ids:
            self._err(400, "http.missing_job_id")
            return
        try:
            result = history_delete([str(item) for item in ids])
        except Exception:                     # noqa: BLE001 - 删不动就说删不动，别 500
            logging.exception("删除历史记录失败")
            self._err(500, "http.history_delete_failed")
            return
        self._json(200, {"ok": True, **result})

    def _api_history(self, query: str) -> None:
        """转换历史：只列已结束的任务（成功 + 失败），新的在前。"""
        qs = parse_qs(query)
        try:
            limit = int(qs.get("limit", ["50"])[0] or 50)
        except ValueError:
            limit = 50
        limit = max(1, min(200, limit))
        items = []
        for jid, job in get_service().history(limit):
            out = job.output
            items.append({
                "job_id": jid,
                "source": job.primary_source.name,
                "target": job.target_format.ext,
                "status": job.status,
                "output": out.name if out is not None else None,
                "output_path": output_path_of(job),
                "is_dir": bool(out is not None and out.is_dir()),
                "note": _note_text(job, self.locale) if job.status == "done" else None,
                "verify": (_verify_text(job, self.locale)
                           if job.status == "done" else None),
                "error": localized_job_error(job, self.locale),
                "error_code": job.error_code if job.status == "failed" else None,
                "error_params": (dict(job.error_params)
                                 if job.status == "failed" and job.error_params
                                 else None),
                "error_kind": (_kind_of(job.error_code)
                               if job.status == "failed" else None),
                "error_kind_text": (_kind_text(job.error_code, self.locale)
                                    if job.status == "failed" else None),
                "error_action": (_kind_action(job.error_code, self.locale)
                                 if job.status == "failed" else None),
                # 从磁盘读回的历史项不给重试：preset 没落盘，重跑会丢编码/范围参数，
                # 与其静默按默认参数再转一遍，不如让人回转换页重新选一次
                "retryable": _job_retryable(job),
                "restored": bool(getattr(job, "restored", False)),
                "duration": _duration_of(job),
                "diagnostics": (_diagnostics(jid, job)
                                if job.status == "failed"
                                and not getattr(job, "restored", False)
                                else None),
                "created_at": job.created_at,
                "finished_at": job.finished_at,
            })
        self._json(200, {"items": items,
                          "stats": _history_stats(items, self.locale)})

    def _api_history_report(self, query: str) -> None:
        """把当前历史导成一份报告文件：md / csv，按查询参数选。

        走下载而不是在页面里渲染：报告是给「交差、贴群、存档」用的，
        能存成文件比能看更重要；手机端也能直接点下载。
        """
        qs = parse_qs(query)
        fmt = (qs.get("format", ["md"])[0] or "md").lower()
        if fmt not in ("md", "csv"):
            self._err(400, "http.bad_report_format", {"value": fmt})
        try:
            limit = int(qs.get("limit", ["200"])[0] or 200)
        except ValueError:
            limit = 200
        limit = max(1, min(500, limit))
        # 带上下筛选：历史页筛完点导出，拿到的就是筛出来的那批
        status = (qs.get("status", [""])[0] or "").strip().lower()
        if status not in ("", "all", "done", "failed"):
            status = ""
        target = (qs.get("target", [""])[0] or "").strip()
        q = (qs.get("q", [""])[0] or "")[:120]
        report = _history_report(limit, self.locale, status=status,
                                 target=target, q=q)
        text = report.render(fmt, report_labels(self.locale))
        if fmt == "csv":
            text = "\ufeff" + text                     # Excel 认 UTF-8 要靠这个头
        name = time.strftime(f"omniform-report-%Y%m%d-%H%M%S.{fmt}")
        self._send(
            200, text.encode("utf-8"),
            "text/csv; charset=utf-8" if fmt == "csv"
            else "text/markdown; charset=utf-8",
            extra_headers={"Content-Disposition":
                           f'attachment; filename="{name}"'})

    def _read_json(self, limit: int = 64 * 1024) -> dict:
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            raise _RequestError("http.empty_body", "空请求体")
        if length > limit:
            raise _RequestError("http.request_too_large", "请求体过大")
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise _RequestError("http.request_not_json",
                                "请求体必须是 JSON 对象")
        return data

    def _api_fonts_preflight(self) -> None:
        """转换前体检：原稿用了哪些字体、本机缺哪些、建议换成什么。

        只读字体表，不做任何转换，所以哪怕文件很大也只是解析一遍页面字体，
        比「转完再说」快得多 —— 这正是本功能存在的意义。
        """
        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._err(400, "http.expected_multipart")
            return
        boundary = ""
        for part in content_type.split(";"):
            part = part.strip()
            if part.startswith("boundary="):
                boundary = part[len("boundary="):].strip('"')
        if not boundary:
            self._err(400, "http.missing_boundary")
            return
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            self._err(400, "http.empty_body")
            return
        if length > MAX_UPLOAD_BYTES:
            self._drain_body(length)
            self._err(413, "http.upload_too_large", {"limit": MAX_UPLOAD_MB})
            return

        import uuid

        batch_dir = UPLOAD_ROOT / f"fontcheck-{uuid.uuid4().hex[:8]}"
        reader = _MultipartReader(_LimitedReader(self.rfile, length),
                                  boundary.encode(), MAX_UPLOAD_BYTES)
        try:
            fields, sources, _rel = self._receive_parts(reader, batch_dir)
        except _UploadTooLarge:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._drain_body(length)
            self._err(413, "http.upload_too_large", {"limit": MAX_UPLOAD_MB})
            return
        except Exception as exc:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._err(400, "http.upload_parse_failed", {"detail": exc})
            return

        try:
            if not sources:
                self._err(400, "http.no_file_uploaded")
                return
            src = sources[0]
            try:
                report = font_module.preflight(
                    src, decisions=effective_font_decisions(),
                    catalog=fontpack.catalog_view())
            except Exception as exc:        # 字体表读失败不该挡住转换
                self._json(200, {
                    "ok": False, "detected": False, "fonts": [],
                    "missing": [], "needs_decision": False,
                    "error": "font.preflight_failed", "detail": str(exc),
                })
                return
            report["ok"] = True
            report["file"] = src.name
            report["checked"] = 1
            report["total"] = len(sources)
            if len(sources) > 1:
                # 多文件时只查第一个：一份 PDF 的字体表通常代表整批，
                # 逐个查会把「点了开始却迟迟不转」变成新的抱怨。
                report["partial"] = True
            self._json(200, report)
        finally:
            shutil.rmtree(batch_dir, ignore_errors=True)

    def _api_fonts_install(self) -> None:
        """下载并安装一个白名单里的开源字体（后台进行，进度另查）。"""
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return

        font_id = str(data.get("id") or "").strip()
        if font_id not in fontpack.CATALOG:
            # 白名单外一律拒绝：这是版权边界，不是参数格式问题
            self._err(400, "font.not_allowed", {"id": font_id})
            return
        font_name = str(data.get("font") or "").strip()
        remember = data.get("remember") is not False

        with _FONT_INSTALL_LOCK:
            if FONT_INSTALL_STATE["running"]:
                self._err(409, "font.installing_busy",
                          {"id": FONT_INSTALL_STATE["font_id"]})
                return
            FONT_INSTALL_STATE.update(
                running=True, font_id=font_id, percent=0,
                message="准备下载", error=None, result=None)

        threading.Thread(target=_run_font_install,
                         args=(font_id, font_name, remember),
                         daemon=True, name=f"font-install-{font_id}").start()
        self._json(202, {"started": True, "id": font_id})

    def _api_fonts_decision(self) -> None:
        """记住/忘掉「这个原字体用哪个替代」。"""
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return

        font_name = str(data.get("font") or "").strip()
        if not font_name:
            self._err(400, "http.name_target_required")
            return
        action = str(data.get("action") or "substitute").strip().lower()
        # 用户没勾「记住选择」：只在本进程生效，不写配置
        persist = data.get("temporary") is not True
        if action == "forget":
            decisions = forget_font_decision(font_name)
        elif action == "keep":
            # 用户自己装好了原字体：不用替代，让文档直接用原字体名
            if persist:
                forget_font_decision(font_name)
            decisions = remember_font_decision(
                font_name, font_module.clean_font_name(font_name),
                persist=persist)
        else:
            family = str(data.get("family") or "").strip()
            if not family:
                subs = font_module.substitute_for(font_name)
                family = subs[0] if subs else ""
            if not family:
                self._err(400, "font.no_substitute", {"font": font_name})
                return
            decisions = remember_font_decision(font_name, family,
                                               persist=persist)
        self._json(200, {"decisions": decisions,
                         "applied": font_module.clean_font_name(font_name)})

    def _api_save_settings(self) -> None:
        """保存设置：输出目录、界面语言。目录必须真实可写，不做静默失败。"""
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return

        cfg = get_config()
        if "output_dir" in data:
            raw = str(data.get("output_dir") or "").strip()
            target = Path(raw) if raw else DEFAULT_OUTPUT_DIR
            try:
                svc = get_service()
                applied = svc.storage.set_default_dir(target)
            except OSError as exc:
                self._err(400, "http.output_not_writable", {"detail": exc})
                return
            cfg.set("output_dir", str(applied))
        if "language" in data:
            raw_lang = str(data.get("language") or "").strip()
            lang = LOCALE_SERVICE.normalize(raw_lang, allow_auto=True)
            if lang is None:
                self._err(400, "http.unsupported_language",
                          {"language": raw_lang})
                return
            cfg.set("language", lang)
        if "locale_catalog_url" in data:
            raw_catalog = str(data.get("locale_catalog_url") or "").strip()
            if raw_catalog:
                try:
                    raw_catalog = check_url(raw_catalog)
                except LocaleStoreError as exc:
                    self._locale_error(exc)
                    return
            cfg.set("locale_catalog_url", raw_catalog)
        if "locale_auto_update" in data:
            cfg.set("locale_auto_update", data.get("locale_auto_update") is True)
        if "locale_require_signature" in data:
            cfg.set("locale_require_signature",
                    data.get("locale_require_signature") is True)
        if "allow_unsigned_updates" in data:
            enabled = data.get("allow_unsigned_updates") is True
            if enabled and data.get("confirm_unsigned") is not True:
                self._err(400, "http.confirm_unsigned")
                return
            cfg.set("allow_unsigned_updates", enabled)
        if "verify_output" in data:
            cfg.set("verify_output", data.get("verify_output") is not False)
        if "output_subdirs" in data:
            raw = str(data.get("output_subdirs") or "none")
            if raw not in ("none", "date", "source", "type"):
                self._err(400, "http.bad_subdirs", {"value": raw})
                return
            cfg.set("output_subdirs", raw)
            svc = get_service()
            if svc.storage is not None:
                svc.storage.set_rules(subdirs=raw)
        if "conflict" in data:
            raw = str(data.get("conflict") or "rename")
            if raw not in CONFLICT_RULES:
                self._err(400, "http.bad_conflict", {"value": raw})
                return
            cfg.set("conflict", raw)
            svc = get_service()
            if svc.storage is not None:
                svc.storage.set_rules(conflict=raw)
        if "history_limit" in data:
            try:
                limit = int(data.get("history_limit"))
            except (TypeError, ValueError):
                self._err(400, "http.bad_history_limit",
                          {"value": data.get("history_limit")})
                return
            limit = min(5000, max(20, limit))
            cfg.set("history_limit", limit)
            store = getattr(get_service(), "history_store", None)
            if store is not None:
                store.limit = limit
        if "files_workers" in data:
            # 改完立刻生效：队列只动线程池的上限，已经开跑的文件照旧做完
            try:
                workers = get_service().queue.set_files_workers(data.get("files_workers"))
            except (TypeError, ValueError):
                self._err(400, "http.bad_files_workers",
                          {"value": data.get("files_workers")})
                return
            cfg.set("files_workers", workers)
        # 桌面壳的托盘与完成通知：只存布尔，读取在桌面壳的回调里每次现取
        if "notify_done" in data:
            cfg.set("notify_done", data.get("notify_done") is not False)
        if "close_to_tray" in data:
            cfg.set("close_to_tray", data.get("close_to_tray") is not False)
        self._json(200, settings_view())
        if cfg.get("locale_auto_update") is True:
            start_locale_auto_update()

    def _api_save_preset(self) -> None:
        """新增/覆盖预设：name 唯一，同名的直接替换。"""
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        name = str(data.get("name") or "").strip()[:40]
        target = str(data.get("target") or "").strip().lower().lstrip(".")[:16]
        if not name or not target:
            self._err(400, "http.name_target_required")
            return
        try:
            quality = int(data.get("quality", 85))
        except (TypeError, ValueError):
            quality = 85
        quality = max(1, min(100, quality))
        profile = str(data.get("profile") or "compat")
        if profile not in ("compat", "compact", "web", "fastcopy"):
            profile = "compat"

        # 预设除了四件套，也记住「保留字符」和「高级参数」：字体子集这种东西
        # 手打一遍码位很麻烦，存下来下次一键套用才谈得上好用。
        cfg = get_config()
        entry: dict = {"name": name, "target": target,
                       "quality": quality, "profile": profile}
        # 「固定在首页」是同名预设的一个属性：重存参数不该把它顺手摘掉，
        # 所以没传这个字段时沿用旧值。
        old = next((p for p in cfg.get("presets", [])
                    if isinstance(p, dict) and p.get("name") == name), None)
        pinned = data.get("pinned")
        entry["pinned"] = (pinned is True) if isinstance(pinned, bool) else bool(
            old and old.get("pinned"))
        font_subset = str(data.get("font_subset") or "").strip()[:200]
        if font_subset:
            entry["font_subset"] = font_subset
        raw_options = str(data.get("options") or "").strip()
        if raw_options:
            try:
                _apply_options({}, raw_options)     # 存前先验，别等转换时才炸
            except _OptionsError as exc:
                self._err(400, exc.code, exc.params)
                return
            entry["options"] = raw_options[:2000]
        presets = [p for p in cfg.get("presets", [])
                   if isinstance(p, dict) and p.get("name") != name]
        presets.insert(0, entry)
        cfg.set("presets", presets[:50])
        self._json(200, {"presets": cfg.get("presets", [])})

    def _api_pin_preset(self) -> None:
        """把某个预设固定到首页（最多 PINNED_MAX 个）：只动这一位，不碰参数。"""
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        name = str(data.get("name") or "").strip()
        want = data.get("pinned") is True
        cfg = get_config()
        presets = [p for p in cfg.get("presets", []) if isinstance(p, dict)]
        target = next((p for p in presets if p.get("name") == name), None)
        if target is None:
            self._err(404, "http.preset_missing", {"name": name})
            return
        pinned_now = sum(1 for p in presets if p.get("pinned") is True)
        if want and target.get("pinned") is not True and pinned_now >= PINNED_MAX:
            self._err(400, "http.pin_limit", {"max": PINNED_MAX})
            return
        target["pinned"] = want
        cfg.set("presets", presets)
        self._json(200, {"presets": presets, "pinned_max": PINNED_MAX})

    def _api_delete_preset(self) -> None:
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        name = str(data.get("name") or "").strip()
        cfg = get_config()
        presets = [p for p in cfg.get("presets", [])
                   if isinstance(p, dict) and p.get("name") != name]
        cfg.set("presets", presets)
        self._json(200, {"presets": presets})

    # ------------------------------------------------------------ 文件夹监视
    def _api_watch_view(self) -> None:
        self._json(200, get_watch().view())

    def _api_watch_save(self) -> None:
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        auto_start = data.get("auto_start")
        try:
            view = get_watch().save_items(
                data.get("items") or [],
                auto_start=auto_start if isinstance(auto_start, bool) else None)
        except watch_module.WatchError as exc:
            self._err(400, exc.code, exc.params)
            return
        self._json(200, view)

    def _api_watch_toggle(self, start: bool) -> None:
        try:
            view = get_watch().start() if start else get_watch().stop()
        except watch_module.WatchError as exc:
            self._err(400, exc.code, exc.params)
            return
        self._json(200, view)

    def _update_info(self, platform: str | None = None):
        url = manifest_url()
        if not url:
            raise UpdateError("未配置更新源：请在 data/config.json 设置 "
                              "update_manifest_url，或设置 OMNIFORM_UPDATE_MANIFEST")
        return check_update(url, __version__, platform=platform)

    def _api_update_check(self, query: str = "") -> None:
        # `?platform=linux-x64` 覆盖本机平台，用来在任意机器上取别的平台的包
        # （Windows 上也能看到并下载 Linux 的 deb/AppImage）。平台串只作为
        # 清单 platforms 的字典键使用，不拼 URL，长度截断防超长日志。
        platform = (parse_qs(query).get("platform", [""])[0] or "").strip()[:32]
        if not manifest_url():
            self._err(400, "update.not_configured")
            return
        try:
            info = self._update_info(platform or None)
        except UpdateError as exc:
            self._json(400, {
                "error": self._t("http.update_failed", {"detail": exc},
                                 fallback=str(exc)),
                "error_code": "http.update_failed",
                "error_params": {"detail": str(exc)},
                "current": __version__,
            })
            return
        self._json(200, {
            "configured": True,
            "current": info.current_version,
            "latest": info.latest_version,
            "available": info.available,
            "notes": info.notes,
            "size": info.size,
            "published_at": info.published_at,
            "platform": info.platform,
            # 本机平台与清单条目的对比：前端据此提示「这些包装不到本机」。
            "local_platform": platform_key(),
            "foreign": info.platform != platform_key(),
            "signed": info.signed,
            "publisher": info.publisher,
            # 同一平台可能有多个包（Windows 只有 exe，Linux 有 AppImage/deb/tar.gz）。
            # 前端只用主下载，"download" 接口可以带 asset 指定其它包。
            "assets": [
                {"name": a.name, "url": a.url, "sha256": a.sha256,
                 "size": a.size}
                for a in info.assets
            ],
            "main_asset": info.assets[0].name if info.assets else "",
        })

    def _api_update_download_progress(self) -> None:
        """下载进度：只读登记表与 data/updates 里的 .part，不联网。"""
        if not _download_targets:
            self._json(200, {"downloading": False})
            return
        name, total = next(reversed(_download_targets.items()))
        root = Path(UPDATE_ROOT)
        final = root / name
        part = root / (name + ".part")
        if final.is_file():
            received = final.stat().st_size
        elif part.is_file():
            received = part.stat().st_size
        else:
            received = 0
        if total:
            received = min(received, total)
        percent = int(received * 100 / total) if total else 0
        self._json(200, {
            "downloading": bool(total) and received < total,
            "name": name,
            "received": received,
            "total": total,
            "percent": percent,
        })

    def _api_update_download(self) -> None:
        # 请求体可选：{"asset": "<文件名>", "platform": "<平台键>"}；
        # 不带 body（老前端）就按本机平台下主下载。
        wanted = ""
        platform = ""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
        except ValueError:
            length = 0
        if length > 0:
            try:
                body = self._read_json()
            except _RequestError as exc:
                self._err(400, exc.code, exc.params)
                return
            except (ValueError, json.JSONDecodeError) as exc:
                self._err(400, "http.request_parse_failed", {"detail": exc})
                return
            wanted = str(body.get("asset") or "").strip()
            platform = str(body.get("platform") or "").strip()[:32]
        if not manifest_url():
            self._err(400, "update.not_configured")
            return
        try:
            info = self._update_info(platform or None)
            if not info.available:
                self._err(409, "http.already_latest")
                return
            planned_name, planned_total = planned_download(info, wanted)
            with _update_lock:
                _download_targets[planned_name] = planned_total
                try:
                    if wanted:
                        asset = find_asset(info, wanted)
                        path = download_asset(asset, UPDATE_ROOT)
                    else:
                        path = download_update(info, UPDATE_ROOT)
                finally:
                    _download_targets.pop(planned_name, None)
        except UpdateError as exc:
            self._err(400, "http.update_failed", {"detail": exc},
                      fallback=str(exc))
            return
        except OSError as exc:
            self._err(500, "http.write_update_failed", {"detail": exc})
            return
        _verified_update_names.add(path.name)
        self._json(200, {
            "version": info.latest_version,
            "filename": path.name,
            "size": path.stat().st_size,
            "sha256": sha256_file(path),
        })

    def _api_update_ack(self) -> None:
        """把上次升级的回执标记为已读；stamp 必须与当前 status 一致。"""
        try:
            data = self._read_json(limit=4 * 1024)
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        stamp = str(data.get("updated_at") or "").strip()
        if not stamp:
            self._err(400, "http.update_ack_missing")
            return
        try:
            result = acknowledge_update_receipt(stamp)
        except UpdateError:
            self._err(409, "http.update_ack_stale")
            return
        except OSError as exc:
            self._err(500, "http.update_ack_failed", {"detail": exc})
            return
        self._json(200, {"ok": True, **result})

    def _api_update_install(self) -> None:
        """确认后静默安装并重启；只允许安装版 + 已签名安装包。"""
        global _installing
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        if data.get("confirm") is not True:
            self._err(400, "http.confirm_install")
            return
        if not is_installed_build():
            self._err(409, "http.portable_no_install")
            return
        if _installing:
            self._err(409, "http.install_in_progress")
            return
        try:
            info = self._update_info()
            requested = str(data.get("version") or "").strip()
            if requested and requested != info.latest_version:
                self._err(409, "http.manifest_changed")
                return
            if not info.available:
                self._err(409, "http.already_latest")
                return
            with _update_lock:
                installer = download_update(info, UPDATE_ROOT)
            signature = describe_code_signature(installer)
        except (UpdateError, SignatureError, OSError) as exc:
            self._json(400, {
                "error": self._t("http.update_failed", {"detail": exc},
                                 fallback=str(exc)),
                "error_code": "http.update_failed",
                "error_params": {"detail": str(exc)},
            })
            return
        status = signature.status
        # 「明确无效」（BadDigest / Unknown 之类）必须直接拒绝；只有 NotSigned
        # 才谈得上放行，NotApplicable 是 macOS 上不适用。
        if status not in ("Valid", "NotApplicable", "NotSigned"):
            detail = (f"（{status} {signature.detail}）" if signature.detail
                      else f"（{status}）")
            self._err(400, "http.signature_verify_failed", {"detail": detail},
                      fallback=f"安装包未通过签名校验，已拒绝自动安装{detail}")
            return
        verified_by = "code-signature"
        if status == "NotSigned":
            # 缺的只是操作系统的代码签名证书，而「谁发的、发的是不是这个包」
            # 已经由两道校验证明：清单带 Ed25519 签名且本机验签通过
            # （info.signed），安装包又与清单里的 SHA-256 逐字节一致
            # （download_update 内部校验）。默认按这条信任链放行，
            # allow_unsigned_updates 退化成「清单本身没签名时」的额外豁免。
            if not (info.signed or unsigned_updates_allowed()):
                detail = (f"（{status} {signature.detail}）"
                          if signature.detail else "")
                self._err(400, "http.signature_verify_failed",
                          {"detail": detail},
                          fallback=f"安装包未通过签名校验，已拒绝自动安装{detail}")
                return
            verified_by = ("manifest+sha256" if info.signed
                           else "unsigned-opt-in")
            if info.publisher or info.signer_thumbprint:
                self._err(400, "http.publisher_unsigned")
                return
        elif status == "Valid" and (info.publisher or info.signer_thumbprint):
            try:
                identity = inspect_signer(installer)
                require_expected_signer(identity, info.publisher,
                                        info.signer_thumbprint)
            except SignatureError as exc:
                self._err(400, "http.signer_mismatch", {"detail": exc},
                          fallback=f"安装包证书身份不符，已拒绝自动安装：{exc}")
                return

        _installing = True
        try:
            spawn_update_helper(installer, Path(sys.executable),
                                list(sys.argv[1:]), os.getpid(),
                                version=info.latest_version,
                                expected_sha256=info.sha256)
        except (UpdateError, OSError) as exc:
            _installing = False
            self._err(500, "http.install_helper_failed", {"detail": exc},
                      fallback=f"启动安装助手失败：{exc}")
            return
        self._json(202, {"ok": True, "restarting": True,
                         "version": info.latest_version,
                         "unsigned": status == "NotSigned",
                         "verified_by": verified_by})
        self.wfile.flush()
        threading.Timer(2.0, _exit_process).start()

    def _api_update_status(self) -> None:
        self._json(200, {"status": read_update_status()})

    def _locale_error(self, exc: Exception) -> None:
        code = getattr(exc, "code", "locale.operation_failed")
        params = getattr(exc, "params", {}) or {}
        self._err(400, code, params, fallback=str(exc))

    def _api_locale_catalog(self) -> None:
        try:
            catalog = _catalog_for_request()
        except LocaleStoreError as exc:
            self._locale_error(exc)
            return
        except OSError as exc:
            self._err(500, "locale.catalog_fetch_failed", {"detail": exc})
            return
        trusted = locale_trusted_keys()
        self._json(200, {
            "catalog_url": locale_catalog_url(),
            "name": catalog.get("name") or "",
            "updated": catalog.get("updated") or "",
            "require_signature": (locale_require_signature()
                                  or catalog.get("requireSignature") is True),
            "trusted_keys": sorted(trusted),
            "locales": catalog_status(catalog, LOCALE_SERVICE,
                                      EXTERNAL_LOCALES_DIR, LOCALES_DIR,
                                      trusted),
        })

    def _api_locale_install(self) -> None:
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        code = str(data.get("code") or "").strip()
        if not CODE_RE.match(code):
            self._err(400, "http.unsupported_language",
                      {"language": data.get("code")})
            return
        try:
            catalog = _catalog_for_request()
            entry = next((item for item in catalog["locales"]
                          if item["code"] == code), None)
            if entry is None:
                raise LocaleStoreError("locale.pack_not_found", code,
                                       {"code": code})
            external = (EXTERNAL_LOCALES_DIR / code / "ui.json").is_file()
            result = install_entry(
                entry, EXTERNAL_LOCALES_DIR,
                trusted=locale_trusted_keys(),
                require_signature=(locale_require_signature()
                                   or catalog.get("requireSignature") is True),
                force=external, builtin_root=LOCALES_DIR)
        except LocaleStoreError as exc:
            self._locale_error(exc)
            return
        except (LocalePackError, OSError, ValueError) as exc:
            self._err(400, "locale.install_failed", {"detail": exc},
                      fallback=str(exc))
            return
        LOCALE_SERVICE.reload()
        _recover_language_setting()
        self._json(200, {
            "ok": True,
            "code": result["code"],
            "version": result.get("version"),
            "signed": result.get("signed"),
            "restart_required": False,
            "language": LOCALE_SERVICE.normalize(
                get_config().get("language"), allow_auto=True),
        })

    def _api_locale_uninstall(self) -> None:
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        code = str(data.get("code") or "").strip()
        if not CODE_RE.match(code):
            self._err(400, "http.unsupported_language",
                      {"language": data.get("code")})
            return
        if not (EXTERNAL_LOCALES_DIR / code / "ui.json").is_file():
            self._err(400, "locale.builtin_readonly", {"code": code})
            return
        try:
            result = uninstall_pack(code, EXTERNAL_LOCALES_DIR)
        except (LocalePackError, OSError) as exc:
            self._err(400, "locale.uninstall_failed", {"detail": exc},
                      fallback=str(exc))
            return
        LOCALE_SERVICE.reload()
        _recover_language_setting()
        self._json(200, {"ok": True, **result,
                         "language": LOCALE_SERVICE.normalize(
                             get_config().get("language"), allow_auto=True)})

    def _api_locale_update(self) -> None:
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        try:
            result = run_locale_update(dry_run=data.get("dry_run") is True)
        except LocaleStoreError as exc:
            self._locale_error(exc)
            return
        except (LocalePackError, OSError, ValueError) as exc:
            self._err(400, "locale.update_failed", {"detail": exc},
                      fallback=str(exc))
            return
        self._json(200, result)

    def _api_update_rollback(self) -> None:
        """确认后安装 data/updates 里保留的上一版安装包。"""
        global _installing
        try:
            data = self._read_json()
        except _RequestError as exc:
            self._err(400, exc.code, exc.params)
            return
        except (ValueError, json.JSONDecodeError) as exc:
            self._err(400, "http.request_parse_failed", {"detail": exc})
            return
        if data.get("confirm") is not True:
            self._err(400, "http.confirm_rollback")
            return
        if not is_installed_build():
            self._err(409, "http.portable_no_rollback")
            return
        if _installing:
            self._err(409, "http.install_in_progress")
            return
        previous = find_previous_installer(UPDATE_ROOT, __version__)
        if previous is None:
            self._err(409, "http.no_previous_installer")
            return
        try:
            signature = describe_code_signature(previous)
        except SignatureError as exc:
            self._err(400, "http.old_signature_verify_failed",
                      {"detail": exc},
                      fallback=f"旧版安装包签名校验失败：{exc}")
            return
        old_status = signature.status
        if old_status not in ("Valid", "NotApplicable", "NotSigned"):
            detail = (f"（{old_status} {signature.detail}）" if signature.detail
                      else f"（{old_status}）")
            self._err(400, "http.old_signature_rejected", {"detail": detail},
                      fallback=f"旧版安装包未通过签名校验，已拒绝回滚{detail}")
            return
        if old_status == "NotSigned" and not unsigned_updates_allowed():
            detail = (f"（{old_status} {signature.detail}）"
                      if signature.detail else "")
            self._err(400, "http.old_signature_rejected",
                      {"detail": detail},
                      fallback=f"旧版安装包未通过签名校验，已拒绝回滚{detail}")
            return
        previous_version = version_from_installer_name(previous)
        _installing = True
        try:
            spawn_update_helper(previous, Path(sys.executable),
                                list(sys.argv[1:]), os.getpid(),
                                version=previous_version,
                                expected_sha256=sha256_file(previous))
        except (UpdateError, OSError) as exc:
            _installing = False
            self._err(500, "http.rollback_helper_failed", {"detail": exc},
                      fallback=f"启动回滚助手失败：{exc}")
            return
        self._json(202, {"ok": True, "restarting": True,
                         "version": previous_version,
                         "unsigned": signature.status == "NotSigned",
                         "verified_by": ("code-signature"
                                         if signature.status != "NotSigned"
                                         else "unsigned-opt-in")})
        self.wfile.flush()
        threading.Timer(2.0, _exit_process).start()

    def _api_update_file(self, query: str) -> None:
        name = parse_qs(query).get("name", [""])[0]
        # 只发本进程校验过 SHA-256 的那几个包（Windows 的 exe、Linux 的
        # AppImage/deb/tar.gz 都走同一规则）；没下载过的一律拒绝。
        if not name or name not in _verified_update_names:
            self._err(400, "http.invalid_name")
            return
        path = (UPDATE_ROOT / name).resolve()
        root = UPDATE_ROOT.resolve()
        if not (root in path.parents or path.parent == root) or not path.is_file():
            self._err(404, "http.file_not_found")
            return
        from urllib.parse import quote
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition",
                         f"attachment; filename=\"{name}\"; "
                         f"filename*=UTF-8''{quote(name, safe='')}")
        self.end_headers()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    def _api_download(self, query: str) -> None:
        qs = parse_qs(query)
        name = qs.get("name", [""])[0]
        # 手机取件链接带的是任务号（产物文件名可能被本地化成中文，直接写进 URL 不保险）。
        # 先按 name 找，name 空或不存在时再用任务号反查产物——两条路都只认输出目录里的文件。
        if not name:
            jid = (qs.get("id") or [""])[0].strip()
            job = get_service().status(jid) if jid else None
            produced = output_path_of(job) if job else ""
            if not produced or not Path(produced).is_file():
                self._err(404, "http.file_not_found")
                return
            name = Path(produced).name
        # 安全检查：只允许文件名，不允许路径穿越
        if not name or "/" in name or "\\" in name or ".." in name:
            self._err(400, "http.invalid_name")
            return
        path = (output_root() / name).resolve()
        root = output_root().resolve()
        if root not in path.parents and path.parent != root:
            self._err(400, "http.invalid_name")
            return
        if not path.exists():
            self._err(404, "http.file_not_found")
            return
        # 带上 Content-Disposition：否则浏览器只能按 URL 末段存成 "download"（无扩展名）
        from urllib.parse import quote
        ascii_name = name.encode("ascii", "ignore").decode().strip()
        if not ascii_name:
            ascii_name = "file" + path.suffix
        disposition = (
            f'attachment; filename="{ascii_name}"; '
            f"filename*=UTF-8''{quote(name, safe='')}"
        )
        # 流式下载：大文件不再整块读进内存
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(path.stat().st_size))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition", disposition)
        self.end_headers()
        with open(path, "rb") as fh:
            while True:
                chunk = fh.read(1 << 20)
                if not chunk:
                    break
                self.wfile.write(chunk)

    # ---------- 产物在线预览 ----------
    # 三个路由共用一条取件规则：只认任务号反查出来的产物，且必须落在输出目录里。
    # 不接受任何前端传来的文件名/路径——预览和下载一样，不能让手机摸到目录外。
    def _preview_path(self, query: str) -> Path | None:
        qs = parse_qs(query)
        jid = (qs.get("id") or [""])[0].strip()
        job = get_service().status(jid) if jid else None
        produced = output_path_of(job) if job else ""
        if not produced:
            return None
        try:
            resolved = Path(produced).resolve()
        except OSError:
            return None
        if not resolved.is_file():
            return None
        roots = [r.resolve() for r in output_roots()]
        if not any(root == resolved or root in resolved.parents for root in roots):
            return None
        return resolved

    def _api_preview_meta(self, query: str) -> None:
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        kind = preview_module.kind_of(path)
        pages = None
        extra: dict[str, object] = {}
        if kind == "document":
            # Word 稿子先排成 PDF 页面（有磁盘缓存），排不了就退成文字；
            # 两条路都拿不到内容才算真的看不了。
            pdf, code, detail = preview_module.office_pdf(path)
            filled = preview_module.pdf_pages(pdf) if pdf is not None else 0
            if pdf is not None and filled > 0:
                kind = "pdf"
                pages = filled
                extra["layout"] = "pages"
            else:
                text = preview_module.office_text(path)
                if not text:
                    self._err(415, "http.preview_office_unavailable",
                              {"reason": (detail or code or "")[:120]})
                    return
                kind = "text"
                extra["layout"] = "text"
                extra["layout_note"] = code or "preview.office_failed"
        elif kind == "pdf":
            pages = preview_module.pdf_pages(path) or None
        elif kind == "image":
            pages = 1
        self._json(200, {
            "ok": True,
            "kind": kind,
            "name": path.name,
            "size": path.stat().st_size,
            "mime": preview_module.mime_of(path),
            "pages": pages,
            "ext": path.suffix.lower().lstrip("."),
            **extra,
        })

    def _preview_pdf(self, path: Path) -> tuple[Path | None, str, str]:
        """预览用的 PDF：本身就是 PDF 就原样，Word/PPT 先排成 PDF（带磁盘缓存）。

        第二个返回值是失败时的错误码，第三个是给人看的补充原因（排版引擎的原话）。
        """
        kind = preview_module.kind_of(path)
        if kind == "pdf":
            return path, "", ""
        if kind == "document":
            pdf, code, detail = preview_module.office_pdf(path)
            if pdf is None:
                return None, "http.preview_office_unavailable", detail or code or ""
            return pdf, "", ""
        return None, "http.preview_unsupported", ""

    def _preview_pdf_error(self, code: str, reason: str) -> None:
        self._err(415, code or "http.preview_unsupported",
                  {"reason": reason[:120]} if reason else None)

    def _api_preview_layer(self, query: str) -> None:
        """一页的文本块，前端拿去铺透明层：能选中、能复制，搜索也有了落点。"""
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        qs = parse_qs(query)
        try:
            page = int((qs.get("page") or ["1"])[0])
        except ValueError:
            page = 1
        pdf, code, detail = self._preview_pdf(path)
        if pdf is None:
            self._preview_pdf_error(code, detail)
            return
        try:
            layer = preview_module.pdf_text_layer(pdf, page)
        except IndexError:
            self._err(400, "http.preview_page_range",
                      {"pages": preview_module.pdf_pages(pdf) or 0})
            return
        except ValueError:
            self._err(415, "http.preview_unsupported")
            return
        self._json(200, {"ok": True, "name": path.name, **layer})

    def _api_preview_search(self, query: str) -> None:
        """全篇找词：返回每页命中的矩形，前端负责高亮与跳页。"""
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        qs = parse_qs(query)
        term = (qs.get("q") or [""])[0]
        if not term.strip():
            self._err(400, "http.preview_search_empty")
            return
        if len(term) > 80:
            self._err(400, "http.preview_search_too_long", {"max": 80})
            return
        pdf, code, detail = self._preview_pdf(path)
        if pdf is None:
            self._preview_pdf_error(code, detail)
            return
        try:
            found = preview_module.pdf_search(pdf, term)
        except ValueError:
            self._err(415, "http.preview_unsupported")
            return
        self._json(200, {"ok": True, "name": path.name, **found})

    def _api_preview_page(self, query: str) -> None:
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        kind = preview_module.kind_of(path)
        qs = parse_qs(query)
        if kind in ("image", "audio", "video"):
            # 图片/音视频原样直出：audio/video 走 Range，手机才能拖动进度条
            self._serve_inline(path, preview_module.mime_of(path))
            return
        if kind == "document":
            pdf, code, detail = preview_module.office_pdf(path)
            if pdf is None:
                self._err(415, "http.preview_office_unavailable",
                          {"reason": (detail or code or "")[:120]})
                return
            path = pdf
            kind = "pdf"
        if kind != "pdf":
            self._err(415, "http.preview_unsupported")
            return
        try:
            page = int((qs.get("page") or ["1"])[0])
        except ValueError:
            page = 1
        try:
            width = int((qs.get("w") or ["1240"])[0])
        except ValueError:
            width = 1240
        # 预览翻页默认 JPEG；「存本页」带 fmt=png 要无损，别的值一律当 JPEG
        fmt = (qs.get("fmt") or ["jpeg"])[0].strip().lower()
        try:
            data, mime = preview_module.render_pdf_page(path, page, width, fmt=fmt)
        except IndexError:
            pages = preview_module.pdf_pages(path)
            self._err(400, "http.preview_page_range", {"pages": pages or 0})
            return
        except ValueError:
            self._err(415, "http.preview_unsupported")
            return
        # 同一页翻回去不重算：渲染结果在 preview 模块里有界缓存，这里不必再叠 HTTP 缓存
        self._send(200, data, mime)

    def _api_preview_pages(self, query: str) -> None:
        """把一段页码存成图片打包下载（1-3,7 这种写法）。

        「存本页」一次只能要一页；发一份 40 页的标书给人看，只能一页页点。
        这里按范围渲染、打成一个 zip 回去：一次点完。
        """
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        kind = preview_module.kind_of(path)
        if kind == "document":
            pdf, code, detail = preview_module.office_pdf(path)
            if pdf is None:
                self._err(415, "http.preview_office_unavailable",
                          {"reason": (detail or code or "")[:120]})
                return
            path = pdf
            kind = "pdf"
        if kind != "pdf":
            self._err(415, "http.preview_unsupported")
            return
        total = preview_module.pdf_pages(path) or 0
        if total <= 0:
            self._err(415, "http.preview_unsupported")
            return

        qs = parse_qs(query)
        spec = (qs.get("pages") or [""])[0].strip()
        wanted = _parse_page_spec(spec, total)
        if wanted is None:
            self._err(400, "http.preview_pages_bad", {"total": total})
            return
        if not wanted:
            self._err(400, "http.preview_page_range", {"pages": total})
            return
        if len(wanted) > PAGE_EXPORT_MAX:
            self._err(400, "http.preview_pages_too_many",
                      {"max": PAGE_EXPORT_MAX, "pages": total})
            return

        try:
            width = int((qs.get("w") or ["1600"])[0])
        except ValueError:
            width = 1600
        fmt = (qs.get("fmt") or ["png"])[0].strip().lower()
        fmt = "jpeg" if fmt in ("jpg", "jpeg") else "png"
        suffix = ".jpg" if fmt == "jpeg" else ".png"

        stem = path.stem or "pages"
        # 文件名跟着界面语言走：中文界面给「第N页」，别的语言用 page-003
        try:
            zh = (self._pick_locale() or "").startswith("zh")
        except Exception:
            zh = False
        buf = io.BytesIO()
        try:
            with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                for page in wanted:
                    data, _mime = preview_module.render_pdf_page(
                        path, page, width, fmt=fmt)
                    # 图上都留页码，一个包解开后不用靠文件名猜顺序
                    name = (f"{stem}-第{page}页{suffix}" if zh
                            else f"{stem}-page-{page:03d}{suffix}")
                    zf.writestr(name, data)
        except IndexError:
            self._err(400, "http.preview_page_range", {"pages": total})
            return
        except ValueError:
            self._err(415, "http.preview_unsupported")
            return

        blob = buf.getvalue()
        display = (f"{stem}-页面图.zip" if zh else f"{stem}-pages.zip")
        from urllib.parse import quote
        ascii_name = display.encode("ascii", "ignore").decode().strip() or "pages.zip"
        self._send(200, blob, "application/zip", extra_headers={
            "Content-Disposition": (
                f'attachment; filename="{ascii_name}"; '
                f"filename*=UTF-8''{quote(display, safe='')}"),
            # 前端要用它说清「这里面是哪些页」
            "X-Omni-Pages": ",".join(str(p) for p in wanted),
        })

    def _api_preview_text(self, query: str) -> None:
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        kind = preview_module.kind_of(path)
        if kind == "sheet":
            # 表格按行列读出来给前端拼 HTML 表；xls/ods 先转 xlsx，转不了就明说
            sheets, truncated = preview_module.read_sheet(path)
            if not sheets:
                self._err(415, "http.preview_office_unavailable", {"reason": ""})
                return
            self._json(200, {
                "ok": True,
                "kind": "sheet",
                "name": path.name,
                "sheets": sheets,
                "truncated": truncated,
            })
            return
        if kind == "document":
            # 排不了版面的机器上，docx 用抽出来的正文顶替；抽不出才报错
            text = preview_module.office_text(path)
            if not text:
                self._err(415, "http.preview_office_unavailable", {"reason": ""})
                return
            self._json(200, {
                "ok": True,
                "kind": "text",
                "name": path.name,
                "text": text,
                "truncated": False,
            })
            return
        if kind not in ("text", "markdown"):
            self._err(415, "http.preview_unsupported")
            return
        text, truncated = preview_module.read_text(path)
        payload = {
            "ok": True,
            "kind": kind,
            "name": path.name,
            "text": text,
            "truncated": truncated,
        }
        if kind == "markdown":
            payload["html"] = preview_module.render_markdown(text)
        self._json(200, payload)

    def _api_preview_export_text(self, query: str) -> None:
        """整份导出纯文本：直接把 .txt 顶给浏览器下载。

        和「复制本页」不同，这条路不受一页的限制；抽不出字（扫描 PDF、纯图产物）
        就明说，不给一个空文件让用户以为导出成功了。
        """
        path = self._preview_path(query)
        if path is None:
            self._err(404, "http.file_not_found")
            return
        try:
            payload = preview_module.document_text(path)
        except ValueError as exc:
            reason = str(exc)
            if reason.startswith("no text"):
                self._err(415, "http.preview_no_text")
            elif "unavailable" in reason:
                self._err(415, "http.preview_office_unavailable", {"reason": reason[:120]})
            else:
                self._err(415, "http.preview_unsupported")
            return
        except Exception as exc:  # pragma: no cover - 兜底不让 500 打到前端
            self._err(415, "http.export_failed", {"reason": str(exc)[:120]})
            return
        text = payload.get("text") or ""
        body = ("\ufeff" + text).encode("utf-8")
        name = path.stem + ".txt"
        from urllib.parse import quote
        ascii_name = name.encode("ascii", "ignore").decode().strip() or "text.txt"
        self.send_response(200)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition",
                         f'attachment; filename="{ascii_name}"; '
                         f"filename*=UTF-8''{quote(name, safe='')}")
        # 让前端能说清「拿了多少」而不必先下载再数：页数/表数/截断与否走这几个头
        self.send_header("X-Export-Chars", str(len(text)))
        self.send_header("X-Export-Pages", str(int(payload.get("pages") or 0)))
        self.send_header("X-Export-Sheets", str(int(payload.get("sheets") or 0)))
        self.send_header("X-Export-Truncated", "1" if payload.get("truncated") else "0")
        self.send_header("Access-Control-Expose-Headers",
                         "X-Export-Chars, X-Export-Pages, X-Export-Sheets, "
                         "X-Export-Truncated, Content-Disposition")
        self.end_headers()
        self.wfile.write(body)

    def _serve_inline(self, path: Path, mime: str) -> None:
        """带 Range 的内联文件流：音视频要能拖进度，图片要能直接显示。"""
        import re as _re
        total = path.stat().st_size
        start, end, status = 0, max(0, total - 1), 200
        raw = self.headers.get("Range") or ""
        match = _re.match(r"bytes=(\d*)-(\d*)$", raw.strip())
        if match and total > 0 and (match.group(1) or match.group(2)):
            if match.group(1):
                start = int(match.group(1))
                end = int(match.group(2)) if match.group(2) else total - 1
            else:
                start = max(0, total - int(match.group(2)))
            if start >= total or start > end:
                self.send_response(416)
                self.send_header("Content-Range", f"bytes */{total}")
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            status = 206
        end = min(end, total - 1)
        length = max(0, end - start + 1)
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(length))
        if status == 206:
            self.send_header("Content-Range", f"bytes {start}-{end}/{total}")
        self.send_header("Cache-Control", "private, max-age=60")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        with open(path, "rb") as fh:
            fh.seek(start)
            left = length
            while left > 0:
                chunk = fh.read(min(1 << 20, left))
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                    return
                left -= len(chunk)

    def do_POST(self) -> None:
        self.locale = self._pick_locale()
        if not self._same_origin():
            self._err(403, "http.cross_origin")
            return
        parsed = urlparse(self.path)
        if not self._lan_gate(parsed.path, "POST"):
            return
        if parsed.path == "/api/lan":
            self._api_lan_toggle()
            return
        if parsed.path == "/api/lan/rotate":
            self._api_lan_rotate()
            return
        if parsed.path == "/api/engines/install":
            engine_id = parse_qs(parsed.query).get("id", [""])[0]
            self._json(200, engine_manager(engine_id).start_install())
            return
        if parsed.path == "/api/engines/uninstall":
            # 只删我们自己下载解出来的 tools/<引擎名>；其余情况原样回报原因，不猜着删
            engine_id = parse_qs(parsed.query).get("id", [""])[0].strip()
            if not engine_id:
                # 空 id 会落到默认引擎上——一个手滑的空请求不该有能力删掉 1.6GB
                self._err(400, "http.missing_engine_id")
                return
            result = engine_manager(engine_id).uninstall()
            invalidate_engine_cache()
            self._json(200, result)
            return
        if parsed.path == "/api/engines/refresh":
            # 「探测失败」那行的重试按钮：作废两层缓存、立刻踢一次后台探测。
            # 本次不等结果（探一轮本机要几秒），页面照 pending 那套自己回来问。
            invalidate_engine_cache()
            rows, pending, error = engine_rows_for_page()
            self._json(200, {"ok": True, "pending": pending,
                             "engines": rows, "engines_error": error})
            return
        if parsed.path == "/api/update/download":
            self._api_update_download()
            return
        if parsed.path == "/api/update/install":
            self._api_update_install()
            return
        if parsed.path == "/api/update/ack":
            self._api_update_ack()
            return
        if parsed.path == "/api/update/rollback":
            self._api_update_rollback()
            return
        if parsed.path == "/api/cancel":
            self._api_cancel(parsed.query)
            return
        if parsed.path == "/api/retry":
            self._api_retry(parsed.query)
            return
        if parsed.path == "/api/fonts/preflight":
            self._api_fonts_preflight()
            return
        if parsed.path == "/api/fonts/install":
            self._api_fonts_install()
            return
        if parsed.path == "/api/fonts/decision":
            self._api_fonts_decision()
            return
        if parsed.path == "/api/settings":
            self._api_save_settings()
            return
        if parsed.path == "/api/settings/pick-dir":
            self._api_pick_output_dir(parsed.query)
            return
        if parsed.path == "/api/settings/clear-cache":
            self._api_clear_cache()
            return
        if parsed.path == "/api/settings/clear-retry-cache":
            self._api_clear_retry_cache()
            return
        if parsed.path == "/api/settings/clear-history":
            self._api_clear_history()
            return
        if parsed.path == "/api/history/delete":
            self._api_history_delete()
            return
        if parsed.path == "/api/reveal":
            self._api_reveal()
            return
        if parsed.path == "/api/locales/install":
            self._api_locale_install()
            return
        if parsed.path == "/api/locales/uninstall":
            self._api_locale_uninstall()
            return
        if parsed.path == "/api/locales/update":
            self._api_locale_update()
            return
        if parsed.path == "/api/presets":
            self._api_save_preset()
            return
        if parsed.path == "/api/presets/delete":
            self._api_delete_preset()
            return
        if parsed.path == "/api/presets/pin":
            self._api_pin_preset()
            return
        if parsed.path == "/api/watch/save":
            self._api_watch_save()
            return
        if parsed.path == "/api/watch/start":
            self._api_watch_toggle(True)
            return
        if parsed.path == "/api/watch/stop":
            self._api_watch_toggle(False)
            return
        if parsed.path != "/api/convert":
            self._err(404, "http.unknown_route")
            return

        content_type = self.headers.get("Content-Type", "")
        if "multipart/form-data" not in content_type:
            self._err(400, "http.expected_multipart")
            return

        boundary = ""
        for part in content_type.split(";"):
            part = part.strip()
            if part.startswith("boundary="):
                boundary = part[len("boundary="):].strip('"')
        if not boundary:
            self._err(400, "http.missing_boundary")
            return

        length = int(self.headers.get("Content-Length", 0) or 0)
        if length <= 0:
            self._err(400, "http.empty_body")
            return
        if length > MAX_UPLOAD_BYTES:
            self._drain_body(length)
            self._err(413, "http.upload_too_large",
                      {"limit": MAX_UPLOAD_MB})
            return

        # 流式落盘：内存里只留一个 chunk，文件内容边读边写
        import uuid
        batch_dir = UPLOAD_ROOT / f"batch-{uuid.uuid4().hex[:8]}"
        reader = _MultipartReader(_LimitedReader(self.rfile, length),
                                  boundary.encode(), MAX_UPLOAD_BYTES)
        try:
            fields, sources, rel_map = self._receive_parts(reader, batch_dir)
        except _UploadTooLarge:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._drain_body(length)
            self._err(413, "http.upload_too_large",
                      {"limit": MAX_UPLOAD_MB})
            return
        except (ConnectionResetError, ConnectionAbortedError, BrokenPipeError):
            # 用户在上传途中关了页面、手机切走、点了取消：连接先断，请求体读不全。
            # 这不是「上传数据坏了」，不用回 400、也不用往日志里写堆栈——
            # 收干净临时目录，把连接关掉就行（响应也送不回去了）。
            shutil.rmtree(batch_dir, ignore_errors=True)
            self.close_connection = True
            return
        except Exception as exc:
            shutil.rmtree(batch_dir, ignore_errors=True)
            # 只把异常类型交出去：原始报文里常带 WinError / 本机路径，
            # 对用户没有用，还会把内部实现暴露在界面上
            self._err(400, "http.upload_parse_failed", {"detail": type(exc).__name__})
            return

        if not sources:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._err(400, "http.no_file_uploaded")
            return

        target_ext = fields.get("target", "webp").lower().lstrip(".")
        try:
            quality = int(fields.get("quality", "85") or 85)
        except ValueError:
            quality = 85

        svc = get_service()
        src_category = None
        try:
            src_category = svc.detector.detect(sources[0]).category
        except Exception:
            pass
        target = self._resolve_target(svc, target_ext, src_category)
        if target is None:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._json(200, {
                "job_id": None, "status": "failed", "progress": 0,
                "output": None, "is_dir": False, "canceled": False,
                "cancelable": False,
                "error": self._t("http.unsupported_target",
                                 {"ext": target_ext.upper()}),
                "error_code": "http.unsupported_target",
                "error_params": {"ext": target_ext.upper()},
            })
            return

        preset: dict = {
            "quality": quality,
            "target_ext": target_ext,
            "profile": fields.get("profile", "compat"),
            "upload_dir": str(batch_dir),          # 任务结束后由全局订阅清理
        }
        # 通用高级参数：与命令行 --option 等价，界面还没做控件的键都从这里进。
        # 先合并，后面每个显式字段再覆盖它——界面控件是用户刚设的值，更具体。
        try:
            _apply_options(preset, fields.get("options") or "")
        except _OptionsError as exc:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._err(400, exc.code, exc.params)
            return
        font_subset = (fields.get("font_subset") or "").strip()
        if font_subset:
            preset["font_subset"] = font_subset     # 字体目标：只保留指定码位
        password = fields.get("password") or ""
        if password:
            preset["password"] = password            # 加密 ZIP/7Z 创建或加密包解压密码
        if fields.get("loudnorm") in ("1", "true", "on"):
            preset["loudnorm"] = True                # 音频目标：两遍响度标准化
        fade = (fields.get("fade") or "").strip()
        if fade:
            preset["fade"] = fade                    # 音频目标：淡入淡出秒数
        for key in ("gain", "limit"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 音频目标：增益 / 峰值限制（dB）
        for key in ("trim_start", "trim_end"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                   # 引擎负责数字校验与越界钳制
        max_edge = (fields.get("max_edge") or "").strip()
        if max_edge:
            preset["max_edge"] = max_edge            # 图片目标：长边像素
        target_kb = (fields.get("target_kb") or "").strip()
        if target_kb:
            preset["target_kb"] = target_kb          # 图片目标体积
        for key in ("bind_side", "bind_line", "gutter_side", "spine_text",
                    "spine_marks"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 装订类：引擎负责取值校验
        for key in ("bind_margin", "bind_holes", "bind_hole_gap",
                    "bind_hole_size", "gutter_size", "spine_pages",
                    "spine_paper", "spine_thickness", "spine_bleed"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 装订类数值参数
        media_size = (fields.get("media_size") or "").strip()
        if media_size:
            preset["media_size"] = media_size        # 视频目标：分辨率，如 1280x720
        for key in ("media_fps", "media_bitrate", "media_abrate",
                    "media_arate", "media_channels", "media_volume"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 媒体参数：引擎负责校验
        if (fields.get("media_no_audio") or "").strip() in ("1", "true", "on"):
            preset["media_no_audio"] = True
        pages = (fields.get("pages") or "").strip()
        if pages:
            preset["pages"] = pages                  # PDF 目标：页码，如 1-3,5
        rotate = (fields.get("rotate") or "").strip()
        if rotate:
            preset["rotate"] = rotate                # PDF 目标：顺时针旋转角度
        for key in ("crop", "watermark"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # PDF 裁剪边距 / 文字水印
        at = (fields.get("at") or "").strip()
        if at:
            preset["at"] = at                        # PDF 插入位置
        frame_at = (fields.get("frame_at") or "").strip()
        if frame_at:
            preset["frame_at"] = frame_at            # 视频抽帧时间点
        for key in ("frame_count", "frame_columns"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 均匀抽帧数量 / 拼版列数
        subtitle = (fields.get("subtitle") or "").strip()
        if subtitle:
            preset["subtitle"] = subtitle            # 视频字幕烧录（上传后的临时路径）
        sheet = (fields.get("sheet") or "").strip()
        if sheet:
            preset["sheet"] = sheet                  # SQLite 数据表名
        form = (fields.get("form") or "").strip()
        if form:
            preset["form"] = form                    # PDF 表单字段，每行 字段名=值
        form_spec = (fields.get("form_spec") or "").strip()
        if form_spec:
            preset["form_spec"] = form_spec          # PDF 新建表单规格（JSON）
        if fields.get("flatten") in ("1", "true", "on"):
            preset["flatten"] = True                 # PDF 表单填写后压平
        for flag in ("image_per_page", "toc_shift_drop",
                     "outline_overwrite", "outline_number_force"):
            if fields.get(flag) in ("1", "true", "on"):
                preset[flag] = True                  # PDF 图片分页目录 / 书签丢弃 / 覆盖书签
        meta = (fields.get("meta") or "").strip()
        if meta:
            preset["meta"] = meta                    # PDF 元数据，每行 键=值
        stamp_image = (fields.get("stamp") or "").strip()
        if stamp_image:
            preset["stamp_image"] = stamp_image       # PDF 盖章图片（上传后的临时路径）
        for key in ("stamp_text", "stamp_at", "stamp_width", "stamp_opacity"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # PDF 盖章文字/位置/宽度/透明度
        for key in ("pagenum_at", "pagenum_format", "pagenum_size",
                    "pagenum_start", "toc", "pdf_user_password",
                    "pdf_owner_password", "pdf_permissions", "nup",
                    "nup_paper", "nup_gap", "nup_order", "booklet_paper",
                    "booklet_gap", "split_level", "flatten_scope",
                    "shrink_dpi", "shrink_quality", "split_parts",
                    "split_every", "resize_paper", "resize_mode",
                    "autocrop_margin", "autocrop_threshold",
                    "label_starts_at", "label_start", "label_style",
                    "label_prefix", "label_front", "image_min_size",
                    "toc_shift", "check_dpi", "redact_text", "redact_pages",
                    "redact_fill", "blank_threshold", "outline_ratio",
                    "outline_max_level", "tile_text", "tile_angle",
                    "tile_size", "tile_gap", "tile_opacity",
                    "annots_format", "outline_number_sep",
                    "outline_number_suffix", "find_text", "find_context",
                    "find_format", "compare_threshold", "font_format",
                    "attach_files", "attach_desc", "bates_prefix",
                    "bates_start", "bates_digits", "bates_suffix",
                    "bates_at", "bates_size", "outline_format",
                    "raster_dpi", "raster_color", "long_dpi", "long_gap",
                    "long_max_height", "margin_size", "margin_gutter",
                    "pages", "tiff_dpi", "tiff_color", "tiff_compress",
                    "thumb_cols", "thumb_width", "thumb_gap",
                    "marks_bleed", "marks_length", "marks_offset",
                    "signature_size", "signature_pad", "bleed_size",
                    "fold_cols", "fold_rows", "fold_length", "fold_style",
                    "reg_offset", "reg_length", "reg_bars", "pc_dpi",
                    "pc_bleed", "color_format", "tile_paper", "tile_overlap",
                    "tile_marks", "guide_paper", "guide_overlap", "guide_width",
                    "mirror_size", "mirror_dpi",
                    "grid_cols", "grid_cell", "grid_gap",
                    "ocr_dpi", "ocr_lang", "ocr_min_chars", "ocr_pages",
                    "grid_bg", "grid_fit",
                    "printer", "copies", "duplex", "print_dpi", "print_to_file"):
            raw = (fields.get(key) or "").strip()
            if raw:
                preset[key] = raw                    # 页码/书签/加密/拼版/小册子参数
        volume_size = (fields.get("volume_size") or "").strip()
        if volume_size.isdigit():
            preset["volume_size"] = int(volume_size) # 分卷大小（MB）
        if target.category == MEDIA:
            preset["cancel_event"] = threading.Event()   # 供 /api/cancel 置位
        if target.category == ARCHIVE:
            if target.ext == "unzip":
                job_sources = [sources[0]]   # 解压只处理第一个压缩包
            else:
                job_sources = sources
                preset["relative_paths"] = rel_map
                preset["output_name"] = self._archive_name(sources, rel_map)
        else:
            # 合并类目标需要多文件一起进同一个任务；单文件转换只取第一个
            job_sources = [sources[0]]
            if target.ext == "pdf-merge":
                job_sources = sources
            elif target.ext == "pdf-insert":
                job_sources = sources          # 第一份是底稿，其余插入
            elif target.ext in ("pdf-compare", "pdf-forms-import"):
                job_sources = sources          # 第一份是主体，第二份是参考/数据文件
            elif target.ext == "pdf-attach-add":
                job_sources = sources          # 第一份是 PDF，其余作为附件嵌入
            elif target.ext in ("pdf-outline-import", "pdf-bookmark-copy"):
                job_sources = sources          # 第一份是待处理 PDF，第二份是数据源
            elif target.ext == "image-grid":
                job_sources = sources              # 多张图片拼一张联系表
            elif target.ext == "pdf":
                try:
                    if svc.detector.detect(sources[0]).category == "image":
                        job_sources = sources      # 多张图片合成一个 PDF
                except Exception:
                    pass

        # 只入队，不等转换完成：立即把 job_id 交还前端去轮询进度
        try:
            jid = svc.convert(job_sources, target, preset=preset,
                              language=self.locale)
        except Exception as exc:
            shutil.rmtree(batch_dir, ignore_errors=True)
            self._err(500, "http.job_create_failed",
                      {"detail": f"{type(exc).__name__}: {exc}"})
            return
        view = job_view(svc, jid, self.locale) or {
            "job_id": jid, "status": "pending", "progress": 0.0,
            "output": None, "is_dir": False, "error": None,
            "canceled": False, "cancelable": False,
        }
        self._json(200, view)

    def _archive_name(self, sources, rel_map) -> str | None:
        """推断压缩包名：文件夹取顶层目录名，单文件去扩展名，多文件叫「压缩包」。"""
        names = [rel_map.get(str(s), s.name).split("/")[0] for s in sources]
        uniq = sorted(set(names))
        if len(uniq) > 1:
            return LOCALE_SERVICE.translate(
                self.locale, "name.archive_bundle", fallback="压缩包")
        top = uniq[0]
        nested = any("/" in rel_map.get(str(s), s.name) for s in sources)
        if not nested and "." in top:
            return top.rsplit(".", 1)[0] or top
        return top

    def _resolve_target(self, svc, ext: str, src_category: str | None = None):
        """按扩展名构造目标 Format（unzip 为压缩域专用伪目标）。

        gif 同时是图片格式与视频导出目标：源是音视频时按 MEDIA 处理，
        否则会走到图片插件报"不支持的转换"。
        """
        ext = ext.lower().lstrip(".")
        if ext == "unzip":
            return Formats.UNZIP
        if ext == "print":
            # 打印是伪目标，不在 EXT_MAP 里；类别跟着源走（图片的打印归图片组，
            # PDF/Word 的归文档组），给错类别 planner 会找不到插件
            return Format("print", src_category if src_category in
                          ("image", "document") else "document")
        if ext == "zip-split":
            return Formats.ZIP_SPLIT
        if ext == "7z-split":
            return Formats.SEVEN_Z_SPLIT
        if ext == "gif" and src_category == "media":
            return Format("gif", "media")
        if ext == "webp" and src_category == "media":
            # 视频转动态 WebP：webp 默认是图片目标，源为音视频时改走媒体引擎
            return Format("webp", "media")
        if ext == "frame" and src_category == "media":
            # 视频按时间点抽帧：产物固定 PNG，由媒体插件规划 -帧.png
            return Format("frame", "media")
        if ext == "alac" and src_category == "media":
            # ALAC 是编码目标而非扩展名，实际封装为 .m4a
            return Format("alac", "media")
        if ext in ("frames", "storyboard") and src_category == "media":
            # 均匀抽帧目录 / 缩略图拼版，只对视频源有效
            return Format(ext, "media")
        if ext == "txt" and src_category == "document":
            # txt 作为输出目标时只有文档域认它；普通 .txt 源仍按未知格式处理
            return Format("txt", "document")
        if ext == "md" and src_category == "document":
            # Markdown 输出目标，同样不改变 .md 源的未知格式定位
            return Format("md", "document")
        if ext == "md" and src_category == "data":
            # 表格导出 Markdown：数据域也有 md 目标
            return Format("md", "data")
        if ext == "html" and src_category == "data":
            # 表格直出单文件 HTML：html 默认是文档目标，数据源要改走数据引擎
            return Format("html", "data")
        if ext == "pdf" and src_category == "data":
            # 表格直出 PDF：数据引擎用 PyMuPDF 排版，不绕 xlsx + LibreOffice
            return Format("pdf", "data")
        src = svc.detector.EXT_MAP.get(ext)
        if src is None:
            return None
        return Format(ext, src.category)

    def _same_origin(self) -> bool:
        """挡掉跨站请求与 DNS rebinding。

        浏览器跨源 POST 一定带 Origin；rebinding 场景下 Host 会是攻击者域名。
        非浏览器客户端（curl / 测试）通常不带 Origin，按本地访问放行。

        开启手机访问后，本机的局域网 IP（192.168.x.x 这类）也算同源——但只认
        「本机自己的地址」，攻击者域名解析到本机仍会被挡。口令校验在
        `_lan_gate` 里，是另一道门。
        """
        host = (self.headers.get("Host") or "").strip().lower()
        local_names = {"127.0.0.1", "localhost", "[::1]", "::1"}
        if lan.bound_lan():
            local_names |= set(lan.lan_ipv4())
        if host:
            if host.startswith("["):
                hostname = host.split("]")[0] + "]"
            elif ":" in host:
                hostname = host.rsplit(":", 1)[0]
            else:
                hostname = host
            if hostname not in local_names:
                return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin:
            port = self.server.server_address[1]
            allowed = {
                f"http://127.0.0.1:{port}",
                f"http://localhost:{port}",
                f"http://[::1]:{port}",
            }
            if lan.bound_lan():
                allowed |= {f"http://{ip}:{port}" for ip in lan.lan_ipv4()}
            if origin not in allowed:
                return False
        return True

    # ------------------------------------------------------------ 手机访问闸门

    def _lan_gate(self, route: str, method: str) -> bool:
        """非本机请求先过这道门：配对页 → 口令换 cookie → 白名单。

        返回 True 表示继续处理；返回 False 表示已经回过包（配对页 / 401 / 403）。
        """
        host = (self.headers.get("Host") or "").split(":")[0].strip().lower()
        if host.startswith("[") or lan.is_loopback(host):
            return True
        # 绑的是局域网地址才算真开着；只改了设置没重启，按未开启处理，别让人白试
        if not lan.bound_lan():
            self._err(403, "http.lan_off")
            return False
        ip = str(self.client_address[0]) if self.client_address else ""
        token = lan.cookie_value(self)
        if token and lan.session_ok(ip, token):
            if lan.allow_method(route, method):
                return True
            self._err(403, "http.lan_scope")
            return False

        qs = parse_qs(urlparse(self.path).query)
        given = (qs.get("t") or [""])[0].strip()
        if method == "GET" and given:
            if lan.locked_out(ip):
                self._send_pair_page("locked")
                return False
            session = lan.try_pair(ip, given)
            if not session:
                self._send_pair_page("wrong")
                return False
            target = route or "/"
            if qs.get("t"):
                # 去掉一次性口令；其余参数按 URL 规则重新编码（文件名可能是中文）
                rest = {k: v[0] for k, v in qs.items() if k != "t" and v}
                pairs = urlencode(rest)
                target = f"{target}?{pairs}" if pairs else target
            self._send(
                303, b"",
                "text/plain; charset=utf-8",
                {
                    "Location": target,
                    "Set-Cookie": f"{lan.COOKIE_NAME}={session}; Path=/; "
                                  "HttpOnly; SameSite=Lax; Max-Age=604800",
                },
            )
            return False
        if method == "GET" and route == "/":
            self._send_pair_page("")
            return False
        self._err(401, "http.lan_paired_only")
        return False

    def _send_pair_page(self, error: str) -> None:
        self._send(200, lan.pair_page(error), "text/html; charset=utf-8")

    def _api_lan_view(self) -> None:
        port = self.server.server_address[1]
        self._json(200, lan.snapshot(port))

    def _api_lan_toggle(self) -> None:
        """开关只认本机：手机侧改监听地址等于给自己开门。"""
        length = int(self.headers.get("Content-Length", 0) or 0)
        if length > 65536:
            self._drain_body(length)
            self._err(413, "http.upload_too_large", {"limit": 1})
            return
        raw = self.rfile.read(length) if length > 0 else b"{}"
        try:
            wanted = json.loads(raw.decode("utf-8") or "{}").get("enabled")
        except (ValueError, UnicodeDecodeError):
            self._err(400, "http.options_invalid")
            return
        if not isinstance(wanted, bool):
            self._err(400, "http.options_invalid")
            return
        cfg = get_config()
        cfg.set("lan_access", wanted)
        lan.set_enabled(wanted)
        if wanted:
            # 开启时换新口令，之前发出去的旧口令立刻作废
            lan.rotate_code()
        self._api_lan_view()

    def _api_lan_rotate(self) -> None:
        lan.rotate_code()
        self._api_lan_view()

    def _api_share(self, query: str) -> None:
        """取件：给手机一个能直接点开的产物下载地址 + 二维码。"""
        qs = parse_qs(query)
        jid = qs.get("id", [""])[0]
        job = get_service().status(jid) if jid else None
        if job is None:
            self._err(404, "http.unknown_job")
            return
        path = output_path_of(job)
        port = self.server.server_address[1]
        active = lan.bound_lan()
        url = ""
        if active and path:
            ips = lan.lan_ipv4()
            if ips:
                # 同时带文件名与任务号：文件名让重启后仍能下载，任务号兜住中文名转义问题
                query = urlencode({
                    "name": Path(path).name,
                    "id": jid,
                    "t": lan.code(),
                })
                url = f"http://{ips[0]}:{port}/api/download?{query}"
        self._json(200, {
            "job": jid,
            "name": Path(path).name if path else "",
            "path": path,
            "size": Path(path).stat().st_size if path and Path(path).is_file() else 0,
            "url": url,
            "qr": lan.qr_data_uri(url) if url else "",
            "code": lan.code() if active else "",
            "active": active,
        })

    def _receive_parts(self, reader: _MultipartReader, batch_dir: Path):
        """把 multipart 各段落盘/取值，返回 (字段, 源文件列表, 相对路径映射)。"""
        fields: dict[str, str] = {}
        sources: list[Path] = []
        rel_map: dict[str, str] = {}

        if not reader.skip_to_first_boundary():
            raise ValueError("缺少 multipart 分隔符")

        while True:
            if reader.peek(2) == b"--":
                break
            reader.consume(2)                 # 分隔符后的 CRLF
            header = reader.read_headers()
            name, filename = self._parse_disposition(header)
            if not name:
                raise ValueError("缺少字段名")
            if filename is None:
                fields[name] = reader.read_field().decode("utf-8", "ignore")
                continue

            seg = safe_parts(filename) or [f"file-{len(sources)}"]
            seg = [_sanitize_segment(part) for part in seg]
            dest = self._unique_dest(batch_dir.joinpath(*seg))
            dest.parent.mkdir(parents=True, exist_ok=True)
            reader.stream_to_file(dest)
            if name == "subtitle":
                # 字幕是附属文件，不参与源文件探测，只把落盘路径交给引擎
                fields["subtitle"] = str(dest)
                continue
            if name == "stamp":
                # 签名/印章图片同样是附属文件
                fields["stamp"] = str(dest)
                continue
            sources.append(dest)
            rel_map[str(dest)] = "/".join(dest.relative_to(batch_dir).parts)
        return fields, sources, rel_map

    @staticmethod
    def _parse_disposition(header: bytes):
        """从 Content-Disposition 头里取字段名与文件名。

        真实客户端写出来的形状不止一种：
        - 浏览器：`name="file"; filename="a.csv"`（带引号）；
        - PowerShell 的 Invoke-WebRequest：`name=target`（无引号），中文文件名还会
          按 RFC 2047 编成 `=?utf-8?B?...?=`；
        - 部分库：`filename*=UTF-8''%E6%A0%B7...`（RFC 5987）。
        以前只认第一种，于是「缺少字段名」或 Windows 写盘 Invalid argument。
        """
        text = header.decode("utf-8", "ignore")
        name = _disposition_value(text, "name")
        raw = _disposition_value(text, "filename*")
        if raw:
            if "''" in raw:                 # charset 段：UTF-8''%E6...
                raw = raw.split("''", 1)[1]
            from urllib.parse import unquote

            filename = unquote(raw)
        else:
            filename = _disposition_value(text, "filename")
        if filename and filename.startswith("=?"):
            filename = _decode_rfc2047(filename)
        return name, filename

    @staticmethod
    def _unique_dest(path: Path) -> Path:
        """同一批上传里的重名文件加 -1、-2，避免互相覆盖。"""
        if not path.exists():
            return path
        stem, suffix = path.stem, path.suffix
        i = 1
        while True:
            candidate = path.with_name(f"{stem}-{i}{suffix}")
            if not candidate.exists():
                return candidate
            i += 1


def create_server(host: str = "127.0.0.1", port: int = 8766) -> ThreadingHTTPServer:
    """创建 HTTP 服务实例（port=0 由系统分配端口，测试与 run() 共用）。"""
    # 同步在这里灌一次字体映射：预热线程是后台的，处理第一单时可能还没跑完。
    try:
        apply_font_overrides()
    except Exception:
        pass
    # 手机访问：记住本次真正绑在哪，并让开关状态与设置一致。
    # 设置里开着却没绑 0.0.0.0（改完没重启）时，snapshot 会如实报 requires_restart。
    try:
        lan.note_bind(host)
        lan.set_enabled(get_config().get("lan_access") is True)
    except Exception:
        pass
    # 上次被杀/断电留下的半截上传批次、以及进程退出时没来得及清的重试副本：
    # 开机扫一遍，别让 .runtime/temp 一路涨。放到后台线程里做——扫几千个陈年目录
    # 可能几秒，不能让首屏等着（OC 极慢盘上更明显）。
    def _startup_sweep() -> None:
        for sweep in (_sweep_stale_uploads, _sweep_stale_retries):
            try:
                sweep()
            except Exception:          # noqa: BLE001 - 清扫失败不影响启动
                LOGGER.exception("开机清扫失败：%s", sweep.__name__)

    threading.Thread(target=_startup_sweep, daemon=True,
                     name="omniform-sweep").start()
    return ThreadingHTTPServer((host, port), APIHandler)


def _warmup() -> None:
    """语言包自动更新 + 引擎探针预热。

    探针会去跑 `soffice --version` 之类的外部命令，本机实测要十几秒；
    以前它在 serve_forever() 之前同步跑，端口已经 listen 但不处理请求，
    首屏就白等。预热失败也不该拦住服务。
    """
    try:
        start_locale_auto_update()
    except Exception:
        pass
    # 升级现场收尾：读一次状态会顺手把「新版本已在跑、状态却停在 installing」
    # 补记成 installed，并清掉过期安装包（每版 150–200 MB，不清就一路堆）。
    try:
        updater_module.read_update_status()
        updater_module.prune_update_installers(__version__)
    except Exception:
        pass
    try:
        _refresh_engines()
    except Exception:
        pass
    # 上次选过的字体映射要立刻生效，否则重启后第一次转换又回到默认别名表，
    # 用户会以为「记住选择」根本没记住。
    try:
        apply_font_overrides()
    except Exception:
        pass
    # 文件夹监视若设了「开机自动启动」，预热阶段顺手拉起来（没有监听项就算了）
    start_watch_if_auto()


def warmup_in_background() -> threading.Thread:
    """起一个守护线程做预热，调用方可以立刻进入 serve_forever()。"""
    thread = threading.Thread(target=_warmup, name="omniform-warmup",
                              daemon=True)
    thread.start()
    return thread


def announce_lan(port: int) -> Path | None:
    """局域网开着时把口令、手机地址报到终端，并写一份 lan-access.txt。

    `run()` 与网页版启动器（`omniform serve`）都调这一份，别各自拼一套文案。
    返回写出去的那个文件（没开局域网就是 None），启动器拿它在停下时清掉——
    一份「看着还能连」的口令留在产物目录里比没有更误导。
    """
    if not lan.bound_lan():
        return None
    print(f"手机访问口令：{lan.code()}", flush=True)
    for url in lan.urls(port):
        print(f"手机访问地址：{url}", flush=True)
    saved = lan.write_access_file(port, output_root() / "lan-access.txt")
    if saved:
        print(f"链接与口令已写入：{saved}", flush=True)
    return Path(saved) if saved else None


def run(host: str = "127.0.0.1", port: int = 8766, lan_access: bool = False) -> None:
    if lan_access:
        host = "0.0.0.0"        # 开关一开就走局域网，命令行与桌面壳共用这条分支
    try:
        server = create_server(host, port)
    except OSError as exc:
        print(f"端口 {host}:{port} 已被占用，无法启动。", flush=True)
        print(f"原因：{exc}", flush=True)
        print("请关闭占用该端口的程序，或修改 web_api.py 中的默认端口。", flush=True)
        raise SystemExit(1) from exc
    actual = server.server_address[1]
    print(f"万象 OmniForm Web 服务已启动：http://127.0.0.1:{actual}", flush=True)
    announce_lan(actual)
    # 先服务、后预热：引擎探针要跑外部命令，同步跑会让首屏白等十几秒。
    warmup_in_background()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止。")
        server.shutdown()


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="万象 OmniForm Web 服务")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认仅本机）")
    parser.add_argument("--port", type=int, default=8766, help="端口（默认 8766）")
    parser.add_argument("--lan", action="store_true",
                        help="允许同一局域网内的手机访问（随机口令 + 二维码）")
    args = parser.parse_args()
    run(args.host, args.port, lan_access=args.lan)
