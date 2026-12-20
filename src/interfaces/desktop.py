"""桌面壳入口：pywebview 加载同一套 web/ 界面。

三种入口共用同一个 ConversionService 与前端资源，只是壳不同。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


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
            "万象 OmniForm",
            f"http://127.0.0.1:{port}",
            width=1180,
            height=780,
            min_size=(900, 600),
        )
        webview.start()
    finally:
        server.shutdown()
        server.server_close()


if __name__ == "__main__":
    main()
