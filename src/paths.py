"""路径约定：源码运行与 PyInstaller 打包后的根目录不同，这里统一。

- RESOURCE_ROOT：只读资源（web/ 前端、内置说明），打包后在 _MEIPASS。
- BASE_ROOT：可写数据与外部引擎（data/、.runtime/、tools/），始终在 exe 旁边。
"""
from __future__ import annotations

import sys
from pathlib import Path

FROZEN = bool(getattr(sys, "frozen", False))

if FROZEN:
    RESOURCE_ROOT = Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent))
    BASE_ROOT = Path(sys.executable).resolve().parent
else:
    BASE_ROOT = Path(__file__).resolve().parent.parent
    RESOURCE_ROOT = BASE_ROOT
