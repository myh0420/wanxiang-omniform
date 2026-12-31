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


def user_data_root() -> Path:
    """用户级数据目录（与装在哪无关）。

    给「写不进去也不影响正确性、但不写就会一直吃亏」的缓存用：程序装到
    `Program Files` 时 `BASE_ROOT` 是只读的，`data/engine_cache.json` 永远写不下，
    于是每次启动都要重新 import 一遍 pyarrow / rapidocr（实测约 2 秒）。
    """
    if sys.platform.startswith("win"):
        return _local_appdata_root()
    if sys.platform == "darwin":
        return Path.home() / "Library" / "Application Support" / "OmniForm"
    return _xdg_data_home()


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


def documents_dir() -> Path:
    """用户「文档」目录。

    Windows 的「文档」可能被 OneDrive 或组策略重定向（实际路径不再是
    `%USERPROFILE%\\Documents`），所以先问系统要已知文件夹；问不到再退回
    `~/Documents`，最后退回 `$HOME`，保证总能返回一个存在的目录。
    """
    if sys.platform.startswith("win"):
        try:
            import ctypes
            from ctypes import wintypes

            class _GUID(ctypes.Structure):
                _fields_ = [
                    ("Data1", wintypes.DWORD),
                    ("Data2", wintypes.WORD),
                    ("Data3", wintypes.WORD),
                    ("Data4", ctypes.c_ubyte * 8),
                ]

            # FOLDERID_Documents = {FDD39AD0-238F-46AF-ADB4-6C85480369C7}
            folder = _GUID(
                0xFDD39AD0, 0x238F, 0x46AF,
                (ctypes.c_ubyte * 8)(0xAD, 0xB4, 0x6C, 0x85, 0x48, 0x03, 0x69, 0xC7),
            )
            buf = ctypes.c_wchar_p()
            code = ctypes.windll.shell32.SHGetKnownFolderPath(
                ctypes.byref(folder), 0, None, ctypes.byref(buf))
            if code == 0 and buf.value:
                found = Path(buf.value)
                ctypes.windll.ole32.CoTaskMemFree(ctypes.cast(buf, ctypes.c_void_p))
                if found.is_dir():
                    return found
        except Exception:
            pass
    candidate = Path.home() / "Documents"
    if candidate.is_dir():
        return candidate
    return Path.home()


def _ensure_dir(path: Path) -> bool:
    """能不能真在这个目录里建文件（顺带把探针删掉）。

    只看 `is_dir()` 不够：有的机器「文档」目录存在却是重定向残留（只读、
    或指向已经不存在的目标），`mkdir` 直接 WinError 2。
    """
    try:
        path.mkdir(parents=True, exist_ok=True)
        probe = path / ".omniform-write-probe"
        probe.write_text("probe", encoding="utf-8")
        try:
            probe.unlink()
        except OSError:
            pass
        return True
    except OSError:
        return False


def _windows_drives() -> list[str]:
    """除系统盘之外、这台机器上确实存在的盘符，形如 `["D:", "E:"]`。

    系统盘不放产物：C 盘要留给系统，转换出来的文件动辄几个 GB，堆在 C 盘上
    只会把机器拖垮。这是本机硬约束，也是普通用户更愿意接受的默认值。
    """
    if not sys.platform.startswith("win"):
        return []
    system = (os.environ.get("SystemDrive") or "C:").rstrip("\\/").upper()
    drives: list[str] = []
    lister = getattr(os, "listdrives", None)      # 3.12+
    if callable(lister):
        try:
            drives = [str(item).rstrip("\\/").upper() + "\\" for item in lister()]
        except OSError:
            drives = []
    if not drives:
        # 老解释器或列举失败：按 D:–Z: 探一遍，能 stat 到根就算有这块盘
        for code in range(ord("D"), ord("Z") + 1):
            letter = f"{chr(code)}:"
            try:
                if Path(letter + "\\").exists():
                    drives.append(letter + "\\")
            except OSError:
                continue
    # 盘符必须带反斜杠：`Path("D:")` 是「D 盘的当前目录」，拼出来会变成相对路径
    return [d for d in drives if d and d != system + "\\"]


def _work_root_candidates() -> list[Path]:
    """`OMNIFORM_WORK_ROOT`：自己指定一个「工作根」，产物落在 `<根>/OmniForm/output`。

    以前这里写死了某个固定的 `<盘>:\\<作者缩写>\\AI` 去找「AI 工作目录」，等于把
    个人习惯烤进公开工具的默认路径——别人的机器上不可能有那个目录，作者自己的
    用户名却跟着代码发到了外网。现在改成显式开关：想统一收在一处就设这个环境
    变量（比如 `E:\\AI`），不设就走「非系统盘 → 文档 → 主目录」那套通用规则。
    """
    raw = os.environ.get("OMNIFORM_WORK_ROOT", "").strip()
    if not raw:
        return []
    try:
        root = Path(raw).expanduser()
    except (OSError, ValueError):
        return []
    if not str(root).strip():
        return []
    return [root / "OmniForm" / "output"]


def _secondary_output_candidates() -> list[Path]:
    """非系统盘上的候选产物目录，按优先级排。

    `OMNIFORM_WORK_ROOT` 给的工作根排最前（用户明确指定的地方优先），
    其余就是每块额外磁盘上的 `<盘>:\\OmniForm\\output`——多一块盘就是多一份余量。
    没有额外磁盘、也没设工作根时返回空，调用方继续往用户目录退。
    """
    roots: list[Path] = list(_work_root_candidates())
    for drive in _windows_drives():
        roots.append(Path(drive) / "OmniForm" / "output")
    return roots


def default_output_root() -> Path:
    """默认输出目录：非系统盘优先，其次用户「文档」下的 `OmniForm/output`。

    以前默认是 `BASE_ROOT/data/output`，也就是软件安装目录里面：装到
    `Program Files` 时那目录不可写（程序只能把数据挤到 `%LOCALAPPDATA%`），
    便携版则跟着安装目录一起被卸载或被清理掉，用户更是想不到去程序目录里找
    转换结果。改成用户自己的目录更符合「转出来的文件是我的东西」，但「文档」
    并不总是可写（重定向残留、组策略、OneDrive 断链），所以按可写性逐个试：
    非系统盘 → 文档 → 用户主目录 → 本地应用数据 → 程序数据目录（兜底）。
    系统盘（通常是 C）不参与：产物动辄几百兆到几个 GB，不该往系统盘堆。
    可用 `OMNIFORM_OUTPUT`（直接指定这个目录）或 `OMNIFORM_WORK_ROOT`
    （指定工作根，产物落在它的 `OmniForm/output` 下）覆盖。
    """
    override = os.environ.get("OMNIFORM_OUTPUT", "").strip()
    if override:
        return Path(override).expanduser()
    candidates = _secondary_output_candidates()
    candidates.append(documents_dir() / "OmniForm" / "output")
    candidates.append(Path.home() / "OmniForm" / "output")
    if sys.platform.startswith("win"):
        candidates.append(_local_appdata_root() / "output")
    elif sys.platform.startswith("linux"):
        candidates.append(_xdg_data_home() / "output")
    else:
        candidates.append(
            Path.home() / "Library" / "Application Support" / "OmniForm" / "output")
    # 兜底：BASE_ROOT 本身就是「可写根」，一定拿得到。
    candidates.append(BASE_ROOT / "data" / "output")
    for candidate in candidates:
        if _ensure_dir(candidate):
            return candidate
    return candidates[-1]


def tool_roots() -> list[Path]:
    """返回可能包含 `tools/` 的根，按“可写覆盖包内”的顺序去重。"""
    roots: list[Path] = []
    for root in (BASE_ROOT, BUNDLE_ROOT, RESOURCE_ROOT):
        if root not in roots:
            roots.append(root)
    return roots
