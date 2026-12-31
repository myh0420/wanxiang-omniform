"""一键启动网页版：`启动-网页版.bat` / `.sh` 只负责找到解释器并调用这里。

真正的实现在 `src/interfaces/serve_launcher.py`——命令行 `omniform serve` 也用那一份，
免得「双击启动」和「终端启动」各长一个样子（前者会挑空闲端口、绑上才开浏览器，
后者以前写死端口、占用了就直接退出）。这里只补 sys.path 并原样转发。
"""
from __future__ import annotations

import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
if str(ROOT / "src") not in sys.path:
    sys.path.insert(0, str(ROOT / "src"))

from interfaces.serve_launcher import main, pick_port, port_busy  # noqa: E402,F401

if __name__ == "__main__":
    raise SystemExit(main())
