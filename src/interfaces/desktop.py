"""桌面壳入口：pywebview 加载同一套 web/ 界面。

三种入口共用同一个 ConversionService 与前端资源，只是壳不同。
"""
from __future__ import annotations

import inspect
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

WINDOW_TITLE = "万象 OmniForm"

# Win32 常量：窗口图标只能靠 WM_SETICON 换，pywebview 的 icon= 在 Windows 后端不生效
WM_SETICON = 0x0080
ICON_SMALL = 0
ICON_BIG = 1
ICON_SMALL2 = 2
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
LR_DEFAULTSIZE = 0x0040

# WM_SETICON 之后窗口持有句柄，进程存活期间不能 DestroyIcon
_ICON_HANDLES: list[int] = []


def window_icon() -> Path | None:
    """随包的 .ico：源码运行时在 src/resources，打包后在 _MEIPASS/resources。"""
    from paths import RESOURCE_ROOT

    candidates = (
        RESOURCE_ROOT / "resources" / "brand" / "logo.ico",
        Path(__file__).resolve().parents[1] / "resources" / "brand" / "logo.ico",
    )
    return next((path for path in candidates if path.is_file()), None)


def _win32_apply_icon(title: str, ico: Path) -> bool:
    """把 ico 装到本进程的主窗口上（标题栏 / Alt-Tab / 任务栏按钮）。

    只做两件事：按 PID + 标题定位 hwnd，然后 SendMessageW(WM_SETICON)。窗口创建
    与图标设置可能不在同一线程，但这些都是全局 API 与同步消息，跨线程安全。
    """
    if sys.platform != "win32" or not ico.is_file():
        return False

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.windll.user32
    user32.FindWindowW.restype = wintypes.HWND
    user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    user32.LoadImageW.restype = wintypes.HANDLE
    user32.LoadImageW.argtypes = [
        wintypes.HINSTANCE,
        wintypes.LPCWSTR,
        wintypes.UINT,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.UINT,
    ]
    user32.SendMessageW.restype = ctypes.c_void_p
    user32.SendMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]

    hwnd = user32.FindWindowW(None, title)
    if not hwnd:
        return False

    big = user32.LoadImageW(None, str(ico), IMAGE_ICON, 0, 0, LR_LOADFROMFILE | LR_DEFAULTSIZE)
    small = user32.LoadImageW(None, str(ico), IMAGE_ICON, 16, 16, LR_LOADFROMFILE)
    if not big and not small:
        return False

    for handle, kind in ((big, ICON_BIG), (small, ICON_SMALL), (small, ICON_SMALL2)):
        if handle:
            user32.SendMessageW(hwnd, WM_SETICON, kind, handle)
            _ICON_HANDLES.append(handle)
    return True


def _win32_set_app_id() -> None:
    """任务栏单独分组，避免和 python.exe 挤成一个按钮组。"""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("OmniForm.Desktop")
    except Exception:  # 老系统缺这个 API 时不影响启动
        pass


def _apply_icon(title: str, ico: Path | None, attempts: int = 6, interval: float = 0.25) -> bool:
    """窗口可能比回调更晚创建，短轮询重试几次。"""
    if ico is None:
        return False
    for index in range(attempts):
        if _win32_apply_icon(title, ico):
            return True
        if index + 1 < attempts:
            time.sleep(interval)
    return False


def purge_stale_webview_temp(max_age: float = 3600.0) -> int:
    """清掉旧版本遗留在临时目录里的 WebView 用户数据（tmp*/EBWebView）。

    旧版 pywebview 隐私模式每次启动都在 %TEMP% 建一个 tmpXXXXXXXX，关闭时删不掉
    就留在盘上。这里只动「里面有 EBWebView、且一小时没被写过」的目录：正在跑的
    实例会持续写，mtime 不会这么久不动。返回清掉的目录数。
    """
    import shutil
    import tempfile

    base = Path(tempfile.gettempdir())
    if not base.is_dir():
        return 0
    now = time.time()
    removed = 0
    for child in base.glob("tmp*"):
        try:
            if not child.is_dir() or not (child / "EBWebView").is_dir():
                continue
            if now - child.stat().st_mtime < max_age:
                continue
            shutil.rmtree(child, ignore_errors=True)
            if not child.exists():
                removed += 1
        except OSError:
            continue
    return removed


def webview_storage_dir() -> Path:
    """WebView2/WebKit 的用户数据目录：固定一处，不再每次启动新建临时目录。

    pywebview 默认 private_mode=True：启动时 mkdtemp 建一个临时用户数据目录，
    关闭时递归删掉。WebView2 的子进程往往还没退干净，删到一半就抛
    WinError 32 并把栈刷到控制台；目录还会残留在 .runtime\\temp 里越积越多。
    固定目录既不报错、又能复用缓存，二次启动更快。
    """
    from paths import BASE_ROOT

    return BASE_ROOT / "data" / "cache" / "webview"


def start_ui(webview, icon: Path | None, title: str = WINDOW_TITLE) -> None:
    """启动 GUI 并装上图标。

    pywebview 6 的 `webview.start(icon=...)` 只在 GTK/QT 生效（Windows 的
    winforms 后端不读它），所以 Windows 上另走 WM_SETICON；两路都传，跨平台都
    有图标。更早的 pywebview 没有 icon 参数，先看签名再决定，否则 TypeError 起不来。
    """
    _win32_set_app_id()
    purge_stale_webview_temp()      # 顺手收掉旧版留在 %TEMP% 的 WebView 目录

    def on_started() -> None:
        _apply_icon(title, icon)

    params = inspect.signature(webview.start).parameters
    kwargs = {}
    if icon is not None and "icon" in params:
        kwargs["icon"] = str(icon)
    # 用户数据目录固定 + 非隐私模式：关闭时不再删临时目录（也就没有 WinError 32）
    if "private_mode" in params:
        kwargs["private_mode"] = False
    if "storage_path" in params:
        storage = webview_storage_dir()
        try:
            storage.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass        # 建不出来就让 pywebview 用默认位置，不因此起不来
        else:
            kwargs["storage_path"] = str(storage)
    webview.start(on_started, **kwargs)


def main() -> None:
    try:
        import webview
    except ImportError:
        print("pywebview 未安装：Windows 请运行 安装依赖.bat，macOS/Linux 请运行 bash install.sh")
        sys.exit(1)

    from interfaces import lan
    from interfaces.web_api import create_server, output_root, start_locale_auto_update

    # 手机访问：设置里开着就绑 0.0.0.0，否则只听本机。两个入口走同一条判断，
    # 免得「命令行能开的手机访问、桌面版开不了」。
    want_lan = False
    try:
        from interfaces.web_api import get_config
        want_lan = get_config().get("lan_access") is True
    except Exception:
        want_lan = False
    host = "0.0.0.0" if want_lan else "127.0.0.1"
    # 端口交给系统分配：8766 被占时不会静默连到别人的服务
    server = create_server(host, 0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    start_locale_auto_update()
    if lan.bound_lan():
        # 桌面模式没有控制台：链接、口令、二维码都落到输出目录，用户翻得到
        lan.write_access_file(port, output_root() / "lan-access.txt")
        lan.write_qr_png(port, output_root() / "lan-access.png")

    try:
        webview.create_window(
            WINDOW_TITLE,
            f"http://127.0.0.1:{port}",
            width=1180,
            height=780,
            min_size=(900, 600),
        )
        start_ui(webview, window_icon())
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
