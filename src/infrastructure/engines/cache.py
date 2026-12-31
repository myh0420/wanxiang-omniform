"""引擎探针结果的磁盘缓存：让页面首屏不必每次 import 大依赖。

`/api/settings` 里的「引擎就绪」要 import pyarrow / pillow_jxl / rapidocr，
冷进程实测 6 秒左右。这些结论在「装了/没装」这个维度上几乎不变，所以缓存到
`data/engine_cache.json`，下一个进程直接读，省掉那次 import。

缓存必须能自己作废，否则用户装了引擎却一直显示缺失。三重校验：

1. 指纹：缓存写入时记下（缓存结构版本 + 程序版本 + 平台 + Python 主次版本 +
   三个 `*_PATH` 环境变量 + 所有 `tools/` 根）。任何一项变了就整份作废。
2. 路径存在性：`ready=true` 的每一条都要求 `path` 真的还在。用户删掉
   `tools/pyarrow` 后第一次读缓存就会作废，不会撒谎。
3. 生存时间：默认 12 小时，`OMNIFORM_ENGINE_CACHE_TTL`（秒）可覆盖。
   `OMNIFORM_NO_ENGINE_CACHE=1` 直接关掉这个缓存。

写入是「临时文件 + 原子替换」，缓存坏了只是丢一次加速，不影响转换。
"""
from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

from paths import BASE_ROOT, tool_roots

CACHE_VERSION = 1
DEFAULT_TTL = 12 * 3600
ENV_TTL = "OMNIFORM_ENGINE_CACHE_TTL"
ENV_DISABLE = "OMNIFORM_NO_ENGINE_CACHE"
# 带失败结论的快照活多久。装在慢盘/网络盘上 `import` 一次要更久时，可以把
# 它调大（别调到健康快照那个量级，否则修好的安装要等一天才自己恢复）。
ENV_FAILED_TTL = "OMNIFORM_ENGINE_FAILED_TTL"

# 环境变量会改变探测结果，任何一项变化都必须让缓存作废。
# 这里刻意不含 `OMNIFORM_HOME`：它只决定历史/产物/临时目录，换个工作目录
# （隔离调试、`--lan` 演示、多份便携版各用各的 home）并不代表引擎装法变了，
# 把它算进指纹会让这份缓存被整份丢掉，白等一次 `import pyarrow` 那种几秒钟。
_ENV_KEYS = ("FFMPEG_PATH", "UNRAR_PATH", "SOFFICE_PATH")

# 只缓存稳定字段：state / progress 属于安装器的实时状态，由接口自己给。
# 但「探不出来」必须跟着缓存走：不带上 probe_failed，下次启动同一个坏安装
# 就会被读成「没装」，用户连「重新探测」的入口都看不到。
_KEEP = (
    "id", "name", "path", "ready", "source", "version",
    "optional", "installable", "download_mb", "message", "probe_failed",
)

# 带失败结论的缓存只能用这么一会儿：用户修好安装之后，下次启动应当自己恢复，
# 而不是被一份 12 小时的成功/失败混合快照按住。
FAILED_TTL = 300.0


def failed_ttl() -> float:
    """失败快照的寿命，`OMNIFORM_ENGINE_FAILED_TTL`（秒）可覆盖。"""
    raw = os.environ.get(ENV_FAILED_TTL, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = FAILED_TTL
        if value > 0:
            return value
    return FAILED_TTL


def cache_path(root: Path | None = None) -> Path:
    base = Path(root) if root is not None else BASE_ROOT
    return base / "data" / "engine_cache.json"


def disabled() -> bool:
    return os.environ.get(ENV_DISABLE, "").strip().lower() in ("1", "true", "yes", "on")


def ttl() -> float:
    raw = os.environ.get(ENV_TTL, "").strip()
    if raw:
        try:
            value = float(raw)
        except ValueError:
            value = DEFAULT_TTL
        if value > 0:
            return value
    return float(DEFAULT_TTL)


def fingerprint() -> str:
    """决定「这份缓存还能不能用」的输入指纹。"""
    from version import __version__

    parts = [
        f"v{CACHE_VERSION}",
        __version__,
        sys.platform,
        f"py{sys.version_info[0]}.{sys.version_info[1]}",
    ]
    parts.extend(f"{key}={os.environ.get(key, '')}" for key in _ENV_KEYS)
    parts.extend(str(path) for path in tool_roots())
    return "|".join(parts)


def load(root: Path | None = None) -> list[dict] | None:
    """读缓存；任何一项校验不过都返回 None（宁可不加速，也不能说谎）。"""
    if disabled():
        return None
    path = cache_path(root)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or data.get("version") != CACHE_VERSION:
        return None
    if data.get("fingerprint") != fingerprint():
        return None
    try:
        age = time.time() - float(data.get("probed_at") or 0)
    except (TypeError, ValueError):
        return None
    if age < 0 or age > ttl():
        return None
    rows = data.get("engines")
    if not isinstance(rows, list) or not rows:
        return None
    cleaned: list[dict] = []
    for row in rows:
        if not isinstance(row, dict):
            return None
        if not isinstance(row.get("ready"), bool) or not row.get("id"):
            return None
        engine = {key: row[key] for key in _KEEP if key in row}
        if "probe_failed" in engine and not isinstance(engine["probe_failed"], bool):
            return None
        if engine["ready"]:
            location = str(engine.get("path") or "")
            if not location or not Path(location).exists():
                return None
        cleaned.append(engine)
    # 这份快照里只要有一条是「探不出来」，就别让它压 12 小时：修好安装之后，
    # 下一个进程该自己重新探一遍，而不是继续显示失败。
    if any(row.get("probe_failed") for row in cleaned) and age > failed_ttl():
        return None
    return cleaned


def save(rows: list[dict], root: Path | None = None) -> None:
    """写缓存；写不进去就当没有缓存，不该影响主流程。"""
    if disabled() or not rows:
        return
    payload = {
        "version": CACHE_VERSION,
        "fingerprint": fingerprint(),
        "probed_at": time.time(),
        "engines": [{key: row[key] for key in _KEEP if key in row} for row in rows],
    }
    path = cache_path(root)
    part = path.with_name(path.name + ".tmp")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        part.write_text(json.dumps(payload, ensure_ascii=False, indent=2),
                        encoding="utf-8")
        part.replace(path)
    except OSError:
        try:
            part.unlink(missing_ok=True)
        except OSError:
            pass


def invalidate(root: Path | None = None) -> None:
    """删掉缓存文件（装完引擎、或用户手动要求重新探测时）。"""
    try:
        cache_path(root).unlink(missing_ok=True)
    except OSError:
        pass
