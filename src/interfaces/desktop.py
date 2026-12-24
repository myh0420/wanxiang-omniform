"""桌面壳入口：pywebview 加载同一套 web/ 界面。

三种入口共用同一个 ConversionService 与前端资源，只是壳不同。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def _apply_window_icon(window: object) -> None:
    """把随包的 .ico 设成窗口图标（标题栏、任务栏、Alt-Tab）。

    pywebview 没有 icon 参数；Windows 后端 `window.native` 是 WinForms 的 Form，
    直接改它的 Icon 就能覆盖掉 python.exe 的默认图标。其它平台、或没装
    pythonnet / System.Drawing 时静默跳过——图标是装饰，不能拖垮启动。
    """
    if not sys.platform.startswith("win"):
        return
    from paths import RESOURCE_ROOT

    # 源码运行时资源在 src/resources，打包后在 _MEIPASS/resources
    candidates = (
        RESOURCE_ROOT / "resources" / "brand" / "logo.ico",
        Path(__file__).resolve().parents[1] / "resources" / "brand" / "logo.ico",
    )
    icon_path = next((p for p in candidates if p.is_file()), None)
    if icon_path is None:
        return
    try:
        import clr

        clr.AddReference("System.Drawing")
        from System.Drawing import Icon as DrawingIcon

        native = getattr(window, "native", None)
        if native is not None:
            native.Icon = DrawingIcon(str(icon_path))
    except Exception:  # noqa: BLE001 - 见 docstring：图标失败不影响开窗
        pass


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
        window = webview.create_window(
            "万象 OmniForm",
            f"http://127.0.0.1:{port}",
            width=1180,
            height=780,
            min_size=(900, 600),
        )
        # 原生窗口就绪后再设图标：create_window 返回时句柄还没建出来
        webview.start(_apply_window_icon, (window,))
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
