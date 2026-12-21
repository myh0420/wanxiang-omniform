"""OCR 附加包（RapidOCR 链）的落盘定位与探测。

RapidOCR 这条链要 onnxruntime + shapely + pyclipper 等，解包后约 200MB，
不能塞进主包。打包版在设置页点「安装」后，会把官方 wheel 解到
``tools/ocr``；本模块负责把它挂到 ``sys.path`` 并对外报告可用性。

设计边界：
- 只做路径挂载与探测，不负责下载（下载在 ``manager.OcrPackManager``）；
- 不覆盖系统已装的 rapidocr：源码环境 pip 装过的会优先被找到；
- 导入失败不抛异常，交给上层 ``ocr.available()`` 走回退链。
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

PACKAGE = "rapidocr_onnxruntime"
_HINT = (
    "RapidOCR 附加包未安装：请在设置页「可选引擎」里点 OCR 那一行的「安装」，"
    "或执行 pip install rapidocr_onnxruntime"
)


def pack_dirs() -> list[Path]:
    """候选目录：可写根/包内 tools/ocr。"""
    try:
        from paths import tool_roots
    except ImportError:  # pragma: no cover - 极端导入顺序
        return []
    return [Path(root) / "tools" / "ocr" for root in tool_roots()]


def ensure_tool_path() -> str:
    """把已装好的附加包目录挂到 sys.path 最前，返回该目录（没有则空串）。"""
    for cand in pack_dirs():
        if (cand / PACKAGE / "__init__.py").is_file():
            text = str(cand)
            if text not in sys.path:
                sys.path.insert(0, text)
            return text
    return ""


def available() -> bool:
    """只查包在不在，不加载 onnxruntime 的二进制扩展。"""
    ensure_tool_path()
    try:
        return importlib.util.find_spec(PACKAGE) is not None
    except (ImportError, ValueError):
        return False


def module_path() -> str:
    if not available():
        return ""
    try:
        import importlib

        module = importlib.import_module(PACKAGE)
        return str(getattr(module, "__file__", "") or "")
    except Exception:  # pragma: no cover - 坏安装只影响状态展示
        return ""


def version() -> str:
    if not available():
        return ""
    try:
        import importlib

        module = importlib.import_module(PACKAGE)
        value = getattr(module, "__version__", "")
        if value:
            return str(value)
    except Exception:  # pragma: no cover
        pass
    for cand in pack_dirs():
        for info in sorted(cand.glob(f"{PACKAGE}-*.dist-info")):
            name = info.name
            parts = name.split("-")
            if len(parts) >= 2:
                return parts[1]
    return ""


def hint() -> str:
    return _HINT
