"""路径约定：源码运行、PyInstaller onedir 与 macOS `.app` 的根目录不同，这里统一。

- RESOURCE_ROOT：只读资源（web/ 前端、内置说明），打包后在 `_MEIPASS`。
- BASE_ROOT：可写数据（data/、.runtime/），Windows/Linux 便携包在可执行文件旁边；
  macOS `.app` 放到 `~/Library/Application Support/OmniForm`，避免写只读的应用包。
- BUNDLE_ROOT：可执行文件所在目录；macOS `.app` 里是 `Contents/MacOS`，用来找随包
  携带的 `tools/`（FFmpeg / UnRAR）。
- tool_roots()：按优先级返回所有可能放 `tools/` 的根，引擎逐个查找。

可用 `OMNIFORM_HOME` 覆盖可写根，便于测试或把数据放到指定目录。
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))


def _mac_app_bundle(exe: Path) -> bool:
    return sys.platform == "darwin" and ".app/Contents/MacOS/" in exe.as_posix()


def _linux_system_install(exe: Path) -> bool:
    """`.deb` 装到 /opt 或 /usr 时，程序目录只读，数据必须放 XDG 目录。"""
    if not sys.platform.startswith("linux"):
        return False
    return exe.as_posix().startswith(("/opt/", "/usr/", "/snap/"))


def _xdg_data_home() -> Path:
    base = os.environ.get("XDG_DATA_HOME") or str(Path.home() / ".local" / "share")
    return Path(base).expanduser() / "OmniForm"


def _local_appdata_root() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base).expanduser() / "OmniForm"


def _windows_dir_unwritable(directory: Path) -> bool:
    """安装到 `Program Files` 时程序目录只读，数据必须放 `%LOCALAPPDATA%`。

    安装包默认装到 `%LOCALAPPDATA%\\Programs`，但向导允许改成全机器安装；
    Windows 的 `os.access` 受只读位影响、不反映 ACL，所以直接写一个探针文件。
    """
    if not sys.platform.startswith("win"):
        return False
    probe = directory / ".omniform-write-probe"
    try:
        probe.write_text("probe", encoding="utf-8")
        probe.unlink()
    except OSError:
        return True
    return False


def _writable_root(app_dir: Path) -> Path:
    """`app_dir` 是打包后 exe 所在目录（源码运行时是仓库根）。

    返回值是实际写数据、放 `tools/` 的根：打包版沿用「exe 目录的上一级」这一既有布局
    （老用户的转换历史、预设、语言包都在那里，不做迁移），源码运行则直接用仓库根。
    """
    override = os.environ.get("OMNIFORM_HOME")
    if override:
        return Path(override).expanduser().resolve()
    if _mac_app_bundle(app_dir):
        return Path.home() / "Library" / "Application Support" / "OmniForm"
    # Linux AppImage 挂载点、/opt 与 /usr 下的系统安装都只读，统一用 XDG 数据目录。
    if sys.platform.startswith("linux") and (
            os.environ.get("APPIMAGE") or _linux_system_install(app_dir)):
        return _xdg_data_home()
    root = app_dir.resolve().parent
    # Windows 全机器安装（Program Files）时该目录不可写，数据改放本地应用数据目录，
    # 否则引擎附加包、外部语言包、日志都会写失败。
    if _windows_dir_unwritable(root):
        return _local_appdata_root()
    return root


if FROZEN:
    RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    BUNDLE_ROOT = Path(sys.executable).resolve().parent
    BASE_ROOT = _writable_root(BUNDLE_ROOT)
else:
    BASE_ROOT = Path(__file__).resolve().parent.parent
    RESOURCE_ROOT = BASE_ROOT
    BUNDLE_ROOT = BASE_ROOT

# 内置语言包随前端资源发布；外部语言包放在可写数据目录，便于用户自行扩展。
LOCALES_DIR = RESOURCE_ROOT / "locales"
EXTERNAL_LOCALES_DIR = BASE_ROOT / "data" / "locales"


def tool_roots() -> list[Path]:
    """返回可能包含 `tools/` 的根，按“可写覆盖包内”的顺序去重。"""
    roots: list[Path] = []
    for root in (BASE_ROOT, BUNDLE_ROOT, RESOURCE_ROOT):
        if root not in roots:
            roots.append(root)
    return roots
