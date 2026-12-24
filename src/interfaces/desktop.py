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


def start_ui(webview, icon: Path | None, title: str = WINDOW_TITLE) -> None:
    """启动 GUI 并装上图标。

    pywebview 6 的 `webview.start(icon=...)` 只在 GTK/QT 生效（Windows 的
    winforms 后端不读它），所以 Windows 上另走 WM_SETICON；两路都传，跨平台都
    有图标。更早的 pywebview 没有 icon 参数，先看签名再决定，否则 TypeError 起不来。
    """
    _win32_set_app_id()

    def on_started() -> None:
        _apply_icon(title, icon)

    kwargs = {}
    if icon is not None and "icon" in inspect.signature(webview.start).parameters:
        kwargs["icon"] = str(icon)
    webview.start(on_started, **kwargs)


def main() -> None:
    try:
        import webview
    except ImportError:
        print("pywebview 未安装：Windows 请运行 安装依赖.bat，macOS/Linux 请运行 bash install.sh")
        sys.exit(1)

    from interfaces.web_api import create_server, start_locale_auto_update

    # 端口交给系统分配：8766 被占时不会静默连到别人的服务
    server = create_server("127.0.0.1", 0)
    port = server.server_address[1]
    t = threading.Thread(target=server.serve_forever, daemon=True)
    t.start()
    start_locale_auto_update()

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
