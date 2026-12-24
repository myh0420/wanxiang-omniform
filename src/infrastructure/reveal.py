"""在系统文件管理器里定位产物：Windows / macOS / Linux 各一套命令。

只做两件事：把「一个路径」翻译成该平台的文件管理器命令行（便于单测），
以及真正把它拉起来（失败给可读原因，不抛穿到接口层）。

安全边界不在这里：允许打开哪些路径由接口层判断（必须是任务产物、
或落在配置的输出目录下），本模块只负责「怎么打开」。
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path


class RevealError(RuntimeError):
    """打不开（没有图形环境、命令缺失、路径不存在）。"""


def _platform() -> str:
    if os.name == "nt":
        return "windows"
    if sys.platform == "darwin":
        return "macos"
    return "linux"


def reveal_command(target: Path, platform: str | None = None) -> list[str]:
    """返回打开 target 所在目录的命令。

    目录 → 直接打开该目录；文件 → 打开其父目录并尽量选中它。
    Windows 的 `explorer` 有个坏习惯：成功也返回 1，因此调用方不能拿
    返回码判断成败，这里只负责拼命令。
    """
    name = platform or _platform()
    path = Path(target)
    if name == "windows":
        if path.is_dir():
            return ["explorer", str(path)]
        # /select, 后面不能有空格，路径含空格也没关系（explorer 自己解析）
        return ["explorer", f"/select,{path}"]
    if name == "macos":
        return ["open", "-R", str(path)] if path.is_file() else ["open", str(path)]
    # Linux：xdg-open 没有「选中文件」的等价能力，退化成打开父目录
    directory = path if path.is_dir() else path.parent
    return ["xdg-open", str(directory)]


def open_in_file_manager(target: str | Path,
                         platform: str | None = None,
                         runner=subprocess.Popen) -> Path:
    """打开 target 所在的目录；返回实际打开的路径（目录）。"""
    path = Path(target)
    if not path.exists():
        raise RevealError(f"路径不存在：{path}")
    name = platform or _platform()
    if name == "linux" and not (os.environ.get("DISPLAY")
                                or os.environ.get("WAYLAND_DISPLAY")):
        raise RevealError("当前环境没有图形桌面，无法打开文件管理器")
    command = reveal_command(path, name)
    try:
        runner(command)          # 不等待：文件管理器是长驻进程
    except FileNotFoundError as exc:
        raise RevealError(f"找不到打开目录的命令：{command[0]}") from exc
    except OSError as exc:
        raise RevealError(f"无法打开目录：{exc}") from exc
    directory = path if path.is_dir() else path.parent
    return directory
