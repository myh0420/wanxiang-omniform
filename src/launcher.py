"""PyInstaller 打包入口。

- 无参数 / 双击：桌面窗口模式
- `OmniForm.exe --web [--port 8766] [--host 127.0.0.1]`：只跑 Web 服务
- `OmniForm.exe --check-engines`：检查外部引擎是否就位

打包后 data/、.runtime/、tools/ 都在 exe 同级目录，前端资源在 _internal/web。
"""
from __future__ import annotations

import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

_CLI_COMMANDS = {"convert", "targets", "watch"}


def is_cli_command(args: list[str]) -> bool:
    """打包入口也接受 CLI 子命令；真正的控制台版是 OmniForm-cli.exe。"""
    return bool(args) and args[0] in _CLI_COMMANDS


def _run_web(args: list[str]) -> None:
    import argparse

    from interfaces.web_api import run

    parser = argparse.ArgumentParser(prog="OmniForm")
    parser.add_argument("--web", action="store_true")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8766)
    parsed, _ = parser.parse_known_args(args)
    run(parsed.host, parsed.port)


def _run_desktop() -> None:
    import webview

    from interfaces.web_api import create_server, start_locale_auto_update

    server = create_server("127.0.0.1", 0)     # 端口 0：系统分配，避免 8766 被占时静默错配
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    start_locale_auto_update()
    try:
        webview.create_window("万象 OmniForm", f"http://127.0.0.1:{port}",
                              width=1180, height=780, min_size=(900, 600))
        webview.start()
    finally:
        server.shutdown()
        server.server_close()


def _configure_stdio() -> None:
    """Windows 控制台默认不是 UTF-8，中文版本号/引擎名会变乱码。"""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        for stream in (sys.stdout, sys.stderr):
            if stream is not None and hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


def main() -> None:
    args = sys.argv[1:]
    _configure_stdio()
    if "--version" in args or "-V" in args:
        from version import __version__

        print(f"万象 OmniForm {__version__}")
        return
    if "--help" in args or "-h" in args:
        print(
            "万象 OmniForm\n\n"
            "用法：\n"
            "  OmniForm                         打开桌面窗口\n"
            "  OmniForm --web [--host H] [--port P]  只启动 Web 服务\n"
            "  OmniForm --check-engines         检查 FFmpeg / UnRAR / LibreOffice\n"
            "  OmniForm targets <文件>           查看可转换目标\n"
            "  OmniForm convert <文件...> <格式> 命令行转换\n"
            "  OmniForm --version               显示版本\n"
        )
        return
    if is_cli_command(args):
        from interfaces.cli import main as cli_main
        cli_main()
        return
    if "--check-engines" in args:
        from interfaces.web_api import engine_status

        for item in engine_status():
            flag = "OK" if item["ready"] else "MISSING"
            print(f"[{flag}] {item['name']}: {item['path'] or '未找到'}")
        return
    if "--web" in args:
        _run_web(args)
    else:
        _run_desktop()


if __name__ == "__main__":
    main()
