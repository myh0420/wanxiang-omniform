"""打包版命令行入口（console=True）。

PyInstaller 的 GUI 入口没有可用的标准输出，watch / convert 的进度和错误
在窗口模式下会丢失。因此单独提供一个带控制台的 OmniForm-cli.exe，
两者复用同一套 interfaces.cli。
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))


def _utf8_console() -> None:
    """PyInstaller 窗口/控制台程序的默认代码页可能不是 UTF-8。"""
    try:
        if sys.platform == "win32":
            import ctypes
            ctypes.windll.kernel32.SetConsoleOutputCP(65001)
        for stream in (sys.stdout, sys.stderr):
            if hasattr(stream, "reconfigure"):
                stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, OSError):
        pass


def main() -> None:
    _utf8_console()
    from interfaces.cli import main as cli_main
    cli_main()


if __name__ == "__main__":
    main()
