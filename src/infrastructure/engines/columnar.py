"""Parquet / ORC 列式表格读写（可选引擎 PyArrow）。

这两个格式没有纯标准库实现，因此只在安装了 PyArrow 时启用：

- 源码环境：``pip install "wanxiang-omniform[columnar]"``；
- 打包版：在设置页点「安装」下载官方 wheel，解包到 ``tools/pyarrow``，
  运行时把该目录加入 ``sys.path``，不污染系统 Python。

设计边界：
- 不把 PyArrow 打进主包，避免所有用户为少数格式多背一份 Arrow；
- 不做流式/分块转换，读取时整表进内存；大文件先切分；
- 嵌套 list/struct/map 统一转 JSON 文本，和 Avro 的处理保持一致；
- 写 Parquet 固定 snappy，写 ORC 用 PyArrow 默认压缩。
"""
from __future__ import annotations

import importlib
import importlib.util
import json
import math
import sys
from datetime import date, datetime, time
from decimal import Decimal
from pathlib import Path

_LABELS = {"parquet": "Parquet", "orc": "ORC"}
_LOAD_HINT = (
    "Parquet / ORC 需要可选引擎 PyArrow：请在设置页点「安装」，"
    '或执行 pip install "wanxiang-omniform[columnar]"'
)


def _ensure_tool_path() -> None:
    """打包版把 wheel 解到 tools/pyarrow；导入前先把它挂到 sys.path。"""
    try:
        from paths import tool_roots
    except ImportError:  # pragma: no cover - 仅在极端导入顺序下发生
        return
    for root in tool_roots():
        candidate = Path(root) / "tools" / "pyarrow"
        if (candidate / "pyarrow" / "__init__.py").is_file():
            text = str(candidate)
            if text not in sys.path:
                sys.path.insert(0, text)
            return


def _load():
    """延迟导入 pyarrow；缺失时给出可操作的中文提示。"""
    _ensure_tool_path()
    try:
        pa = importlib.import_module("pyarrow")
        parquet = importlib.import_module("pyarrow.parquet")
        orc = importlib.import_module("pyarrow.orc")
    except ImportError as exc:
        raise RuntimeError(_LOAD_HINT) from exc
    return pa, parquet, orc


def available() -> bool:
    """只查模块是否存在，不真正加载 pyarrow 的二进制扩展。"""
    _ensure_tool_path()
    try:
        return importlib.util.find_spec("pyarrow") is not None
    except (ImportError, ValueError):
        return False


def version() -> str:
    if not available():
        return ""
    try:
        return str(importlib.import_module("pyarrow").__version__)
    except Exception:  # pragma: no cover - 坏安装只影响状态展示
        return ""


def module_path() -> str:
    if not available():
        return ""
    try:
        return str(importlib.import_module("pyarrow").__file__ or "")
    except Exception:  # pragma: no cover
        return ""


# --------------------------------------------------------------------------
# 读：Arrow → Table 的二维值
# --------------------------------------------------------------------------
def _cell(value: object) -> object:
    """把 Arrow 的 Python 值压成现有 Table 能处理的类型。"""
    if value is None:
        return None
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return f"[二进制 {len(value)} 字节]"
    if isinstance(value, float) and not math.isfinite(value):
        # NaN/Inf 无法稳定写进 JSON/XLSX，转文本保留可见信息
        if math.isnan(value):
            return "NaN"
        return "Infinity" if value > 0 else "-Infinity"
    if isinstance(value, (dict, list, tuple)):
        try:
            return json.dumps(value, ensure_ascii=False, default=_json_default)
        except (TypeError, ValueError):
            return str(value)
    if isinstance(value, (date, datetime, time, Decimal)):
        return value
    if isinstance(value, (str, int, float, bool)):
        return value
    return str(value)


def _json_default(obj: object) -> str:
    if isinstance(obj, (date, datetime, time, Decimal)):
        return obj.isoformat() if hasattr(obj, "isoformat") else str(obj)
    return str(obj)


def _table_from_arrow(table, label: str):
    from .tabular import _normalize

    headers = [str(name) for name in table.column_names]
    if not headers:
        raise ValueError(f"{label} 文件没有任何列")
    # 按列取而不是 to_pylist()：后者用 dict 表示行，会把同名重复列吞掉
    columns = [column.to_pylist() for column in table.columns]
    rows = [[_cell(value) for value in values]
            for values in zip(*columns, strict=False)]
    return _normalize(headers, rows)


def _read(path: Path, ext: str):
    pa, parquet, orc = _load()
    label = _LABELS[ext]
    try:
        table = parquet.read_table(path) if ext == "parquet" else orc.read_table(path)
    except Exception as exc:
        raise ValueError(f"无法读取 {label} 文件：{_detail(exc)}") from exc
    return _table_from_arrow(table, label)


def read_parquet(path: Path):
    return _read(Path(path), "parquet")


def read_orc(path: Path):
    return _read(Path(path), "orc")


# --------------------------------------------------------------------------
# 写：Table → Arrow
# --------------------------------------------------------------------------
def _detail(exc: Exception) -> str:
    text = str(exc).strip().splitlines()
    return text[0][:240] if text else type(exc).__name__


def _clean_headers(headers: list) -> list[str]:
    counts: dict[str, int] = {}
    clean: list[str] = []
    for i, raw in enumerate(headers):
        name = str(raw).strip() if raw not in (None, "") else ""
        name = name or f"列{i + 1}"
        if name in counts:
            counts[name] += 1
            name = f"{name}_{counts[name]}"
        else:
            counts[name] = 1
        clean.append(name)
    return clean


def _text(value: object) -> str:
    if isinstance(value, bytes):
        try:
            return value.decode("utf-8")
        except UnicodeDecodeError:
            return f"[二进制 {len(value)} 字节]"
    if isinstance(value, (dict, list, tuple)):
        return json.dumps(value, ensure_ascii=False, default=_json_default)
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (date, datetime, time)):
        return value.isoformat()
    if isinstance(value, bool):
        return "true" if value else "false"
    return str(value)


def _decimal_type(values: list[Decimal]):
    scale = 0
    digits = 1
    for item in values:
        exponent = item.as_tuple().exponent
        scale = max(scale, -exponent if exponent < 0 else 0)
        digits = max(digits, len(item.as_tuple().digits))
    precision = min(38, max(digits, scale))
    if scale > precision:
        return None
    return precision, scale


def _infer_type(pa, values: list[object]):
    real = [v for v in values if v is not None]
    if not real:
        # 全空列用字符串，Parquet/ORC 都能落盘，读回仍是空值
        return pa.string(), _text
    if all(isinstance(v, bool) for v in real):
        return pa.bool_(), bool
    if all(isinstance(v, int) and not isinstance(v, bool) for v in real):
        if all(-(2 ** 63) <= v < 2 ** 63 for v in real):
            return pa.int64(), int
        return pa.string(), _text
    if all(isinstance(v, (int, float, Decimal)) and not isinstance(v, bool)
           for v in real):
        decimals = [v for v in real if isinstance(v, Decimal)]
        if len(decimals) == len(real):
            spec = _decimal_type(decimals)
            if spec is not None:
                precision, scale = spec
                try:
                    return pa.decimal128(precision, scale), Decimal
                except Exception:  # pragma: no cover - pyarrow 版本差异
                    pass
        if any(isinstance(v, Decimal) for v in real):
            return pa.string(), _text
        return pa.float64(), float
    if all(isinstance(v, bytes) and not isinstance(v, bytearray) for v in real):
        return pa.binary(), bytes
    if all(isinstance(v, datetime) and v.tzinfo is None for v in real):
        return pa.timestamp("us"), datetime
    if all(isinstance(v, date) and not isinstance(v, datetime) for v in real):
        return pa.date32(), date
    if all(isinstance(v, time) and v.tzinfo is None for v in real):
        return pa.time64("us"), time
    return pa.string(), _text


def _to_arrow(pa, headers: list[str], rows: list[list[object]]):
    columns = []
    for index in range(len(headers)):
        values = [row[index] if index < len(row) else None for row in rows]
        typ, convert = _infer_type(pa, values)
        if convert is _text:
            column = [None if v is None else _text(v) for v in values]
        elif typ == pa.float64():
            column = [None if v is None else float(v) for v in values]
        elif convert is Decimal:
            column = [None if v is None else v for v in values]
        else:
            column = values
        try:
            columns.append(pa.array(column, type=typ))
        except Exception as exc:
            raise ValueError(f"列「{headers[index]}」无法写成 {typ}：{_detail(exc)}") from exc
    return pa.table(columns, names=headers)


def _write(path: Path, ext: str, headers: list, rows: list[list], pa) -> None:
    clean = _clean_headers(headers)
    arrow = _to_arrow(pa, clean, rows)
    _, parquet, orc = _load()
    label = _LABELS[ext]
    try:
        if ext == "parquet":
            parquet.write_table(arrow, path, compression="snappy")
        else:
            orc.write_table(arrow, path)
    except Exception as exc:
        raise ValueError(f"无法写出 {label} 文件：{_detail(exc)}") from exc


def write_parquet(headers: list, rows: list[list], path: Path) -> None:
    _write(Path(path), "parquet", headers, rows, _load()[0])


def write_orc(headers: list, rows: list[list], path: Path) -> None:
    _write(Path(path), "orc", headers, rows, _load()[0])
