"""JPEG XL 图片读写（可选引擎 pillow-jxl-plugin）。

JPEG XL 没有 Pillow 内置读写器，依赖 ``pillow-jxl-plugin``：

- 源码环境：``pip install "wanxiang-omniform[jxl]"``；
- 打包版：设置页按需下载官方 wheel，解包到 ``tools/jxl``，
  运行时把该目录加入 ``sys.path``，不污染系统 Python。

插件导入时会把 JXL 的打开/保存器注册进 Pillow，所以 ``available()``
本身就是“注册”动作。设计边界：只走 Pillow 能表达的单帧图像，
多帧 JXL 只保留第一帧；不提供无损/effort 等高级参数。
"""
from __future__ import annotations

import importlib
import importlib.util
import sys
from pathlib import Path

_PACKAGE = "pillow_jxl"
_HINT = (
    "JPEG XL 需要可选引擎 pillow-jxl-plugin：请在设置页点「安装」，"
    '或执行 pip install "wanxiang-omniform[jxl]"'
)


def _ensure_tool_path() -> None:
    """打包版把 wheel 解到 tools/jxl；导入前先把它挂到 sys.path。"""
    try:
        from paths import tool_roots
    except ImportError:  # pragma: no cover - 仅在极端导入顺序下发生
        return
    for root in tool_roots():
        candidate = Path(root) / "tools" / "jxl"
        if (candidate / _PACKAGE / "__init__.py").is_file():
            text = str(candidate)
            if text not in sys.path:
                sys.path.insert(0, text)
            return


def available() -> bool:
    """插件是否可导入；导入成功后 Pillow 已注册 JXL 读写器。"""
    _ensure_tool_path()
    try:
        importlib.import_module(_PACKAGE)
        return True
    except Exception:
        return False


def module_path() -> str:
    _ensure_tool_path()
    try:
        spec = importlib.util.find_spec(_PACKAGE)
    except (ImportError, ValueError):
        return ""
    if spec is None:
        return ""
    if spec.submodule_search_locations:
        for location in spec.submodule_search_locations:
            init = Path(location) / "__init__.py"
            if init.is_file():
                return str(init)
    return spec.origin or ""


def version() -> str:
    try:
        from importlib.metadata import version as dist_version

        return dist_version("pillow-jxl-plugin")
    except Exception:
        return ""


def hint() -> str:
    return _HINT
