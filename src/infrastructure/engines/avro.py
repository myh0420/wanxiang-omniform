"""Avro Object Container File 读写（纯标准库，不依赖 fastavro / pyarrow）。

只实现二维表需要的子集：
- 顶层必须是 record；字段按列展开。
- 支持 null / boolean / int / long / float / double / bytes / string /
  record / enum / array / map / union / fixed。
- 压缩支持 null、deflate、bzip2、xz；snappy / zstandard 明确报错。
- 写出固定 deflate，字段名做 Avro 合法化，原始中文列名放在自定义 label 里。

设计边界：不做 schema 演进、别名解析、逻辑类型换算（timestamp 等按原始整数读）。
"""
from __future__ import annotations

import bz2
import json
import lzma
import re
import secrets
import struct
import zlib
from pathlib import Path

MAGIC = b"Obj\x01"
CODECS = {"null", "deflate", "bzip2", "xz"}
_UNSUPPORTED = {"snappy", "zstandard", "zstd"}


class AvroError(ValueError):
    pass


class _Reader:
    def __init__(self, data: bytes) -> None:
        self.data = data
        self.pos = 0

    def read(self, n: int) -> bytes:
        if n < 0 or self.pos + n > len(self.data):
            raise AvroError("Avro 数据在块内被截断")
        out = self.data[self.pos:self.pos + n]
        self.pos += n
        return out

    def byte(self) -> int:
        return self.read(1)[0]

    def long(self) -> int:
        shift = 0
        acc = 0
        while True:
            b = self.byte()
            acc |= (b & 0x7F) << shift
            if not b & 0x80:
                break
            shift += 7
            if shift > 70:
                raise AvroError("Avro 变长整数过长")
        return (acc >> 1) ^ -(acc & 1)

    def bytes(self) -> bytes:
        n = self.long()
        if n < 0:
            raise AvroError("Avro 字节长度为负数")
        return self.read(n)

    def string(self) -> str:
        try:
            return self.bytes().decode("utf-8")
        except UnicodeDecodeError as exc:
            raise AvroError("Avro 字符串不是合法 UTF-8") from exc


class _Writer:
    def __init__(self) -> None:
        self.buf = bytearray()

    def write(self, data: bytes) -> None:
        self.buf.extend(data)

    def byte(self, value: int) -> None:
        self.buf.append(value & 0xFF)

    def long(self, value: int) -> None:
        n = (value << 1) ^ (value >> 63)
        while n & ~0x7F:
            self.byte((n & 0x7F) | 0x80)
            n >>= 7
        self.byte(n)

    def bytes(self, data: bytes) -> None:
        self.long(len(data))
        self.write(data)

    def string(self, text: str) -> None:
        self.bytes(text.encode("utf-8"))


# --------------------------------------------------------------------------
# 命名类型注册
# --------------------------------------------------------------------------
def _register(schema: object, names: dict[str, dict]) -> None:
    if isinstance(schema, list):
        for item in schema:
            _register(item, names)
        return
    if not isinstance(schema, dict):
        return
    kind = schema.get("type")
    if kind in ("record", "enum", "fixed") and schema.get("name"):
        full = schema["name"]
        if schema.get("namespace") and "." not in full:
            full = f"{schema['namespace']}.{full}"
        names[full] = schema
        names[schema["name"]] = schema
    if kind == "record":
        for field in schema.get("fields", []):
            _register(field.get("type"), names)
    elif kind == "array":
        _register(schema.get("items"), names)
    elif kind == "map":
        _register(schema.get("values"), names)
    elif isinstance(kind, (dict, list)):
        _register(kind, names)
    for key in ("items", "values"):
        if key in schema:
            _register(schema[key], names)


def _resolve(schema: object, names: dict[str, dict]) -> object:
    if isinstance(schema, str) and schema in names:
        return names[schema]
    return schema


# --------------------------------------------------------------------------
# 解码
# --------------------------------------------------------------------------
def _decode(schema: object, reader: _Reader, names: dict[str, dict]) -> object:
    schema = _resolve(schema, names)
    if isinstance(schema, list):                    # union
        index = reader.long()
        if index < 0 or index >= len(schema):
            raise AvroError(f"Avro union 分支下标越界：{index}")
        return _decode(schema[index], reader, names)
    if isinstance(schema, str):
        kind = schema
    elif isinstance(schema, dict):
        kind = schema.get("type")
        if isinstance(kind, (dict, list)):
            return _decode(kind, reader, names)
    else:
        raise AvroError("Avro schema 节点无效")

    if kind == "null":
        return None
    if kind == "boolean":
        return reader.byte() != 0
    if kind in ("int", "long"):
        return reader.long()
    if kind == "float":
        return struct.unpack("<f", reader.read(4))[0]
    if kind == "double":
        return struct.unpack("<d", reader.read(8))[0]
    if kind == "bytes":
        return reader.bytes()
    if kind == "string":
        return reader.string()
    if kind == "record":
        return {f.get("label") or f["name"]: _decode(f["type"], reader, names)
                for f in schema.get("fields", [])}
    if kind == "enum":
        idx = reader.long()
        symbols = schema.get("symbols", [])
        if idx < 0 or idx >= len(symbols):
            raise AvroError("Avro enum 下标越界")
        return symbols[idx]
    if kind == "array":
        return _decode_blocks(reader, lambda r: _decode(schema["items"], r, names))
    if kind == "map":
        return _decode_blocks(reader, lambda r: (r.string(),
                                                 _decode(schema["values"], r, names)),
                              is_map=True)
    if kind == "fixed":
        return reader.read(int(schema.get("size", 0)))
    raise AvroError(f"暂不支持 Avro 类型：{kind}")


def _decode_blocks(reader: _Reader, item, is_map: bool = False) -> object:
    out = {} if is_map else []
    while True:
        count = reader.long()
        if count == 0:
            return out
        if count < 0:
            count = -count
            reader.long()                    # 块字节数，跳过即可
        for _ in range(count):
            value = item(reader)
            if is_map:
                out[value[0]] = value[1]
            else:
                out.append(value)


def _cell(value: object) -> object:
    """把 Avro 值压成表格单元格：嵌套结构转 JSON，二进制转可读占位。"""
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, (bytes, bytearray, memoryview)):
        raw = bytes(value)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return f"[二进制 {len(raw)} 字节]"
        return text if text.isprintable() or not text else f"[二进制 {len(raw)} 字节]"
    return value


def read_avro(path: Path) -> tuple[list[str], list[list[object]]]:
    data = path.read_bytes()
    if not data.startswith(MAGIC):
        raise AvroError("不是有效的 Avro 文件（缺少 Obj\\x01 魔数）")
    reader = _Reader(data[4:])
    meta = _decode_blocks(reader, lambda r: (r.string(), r.bytes()), is_map=True)
    try:
        raw_schema = meta.get("avro.schema")
        codec = meta.get("avro.codec", b"null").decode("utf-8")
    except AttributeError as exc:
        raise AvroError("Avro 文件头元数据无效") from exc
    if not raw_schema:
        raise AvroError("Avro 文件缺少 avro.schema")
    try:
        schema = json.loads(raw_schema.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AvroError("Avro schema 不是合法 JSON") from exc
    if codec in _UNSUPPORTED:
        raise AvroError(f"Avro 使用了 {codec} 压缩，当前版本不支持；"
                        "请转成 deflate 或 null 后再试")
    if codec not in CODECS:
        raise AvroError(f"未知的 Avro 压缩编码：{codec}")
    if not isinstance(schema, dict) or schema.get("type") != "record":
        raise AvroError("仅支持顶层为 record 的 Avro 文件")

    names: dict[str, dict] = {}
    _register(schema, names)
    sync = reader.read(16)
    fields = schema.get("fields", [])
    headers = [str(f.get("label") or f.get("name") or f"列{i + 1}")
               for i, f in enumerate(fields)]
    rows: list[list[object]] = []
    while reader.pos < len(reader.data):
        count = reader.long()
        if count == 0:
            continue
        if count < 0:
            raise AvroError("Avro 块记录数不能为负数")
        size = reader.long()
        payload = reader.read(size)
        if codec == "deflate":
            payload = zlib.decompress(payload, -15)
        elif codec == "bzip2":
            payload = bz2.decompress(payload)
        elif codec == "xz":
            payload = lzma.decompress(payload)
        block = _Reader(payload)
        for _ in range(count):
            values = [_decode(f["type"], block, names) for f in fields]
            rows.append([_cell(v) for v in values])
        if block.pos != len(block.data):
            raise AvroError("Avro 块解码后仍有剩余字节，文件可能损坏")
        if reader.read(16) != sync:
            raise AvroError("Avro 同步标记不匹配，文件可能损坏")
    return headers, rows


# --------------------------------------------------------------------------
# 编码
# --------------------------------------------------------------------------
def _encode(schema: object, value: object, writer: _Writer,
            names: dict[str, dict]) -> None:
    schema = _resolve(schema, names)
    if isinstance(schema, list):
        index, branch = _pick_branch(schema, value)
        writer.long(index)
        _encode(branch, value, writer, names)
        return
    if isinstance(schema, dict) and isinstance(schema.get("type"), (dict, list)):
        _encode(schema["type"], value, writer, names)
        return
    kind = schema if isinstance(schema, str) else schema.get("type")
    if kind == "null":
        return
    if kind == "boolean":
        writer.byte(1 if value else 0)
        return
    if kind in ("int", "long"):
        writer.long(int(value))
        return
    if kind == "float":
        writer.write(struct.pack("<f", float(value)))
        return
    if kind == "double":
        writer.write(struct.pack("<d", float(value)))
        return
    if kind == "bytes":
        writer.bytes(value if isinstance(value, bytes) else str(value).encode("utf-8"))
        return
    if kind == "string":
        writer.string("" if value is None else str(value))
        return
    if kind == "record":
        obj = value if isinstance(value, dict) else {}
        for f in schema.get("fields", []):
            _encode(f["type"], obj.get(f.get("label") or f["name"]), writer, names)
        return
    if kind == "enum":
        symbols = schema.get("symbols", [])
        idx = symbols.index(value) if value in symbols else 0
        writer.long(idx)
        return
    if kind == "array":
        items = value if isinstance(value, list) else []
        if items:
            writer.long(len(items))
            for item in items:
                _encode(schema["items"], item, writer, names)
        writer.long(0)
        return
    if kind == "map":
        obj = value if isinstance(value, dict) else {}
        if obj:
            writer.long(len(obj))
            for key, item in obj.items():
                writer.string(str(key))
                _encode(schema["values"], item, writer, names)
        writer.long(0)
        return
    if kind == "fixed":
        size = int(schema.get("size", 0))
        raw = value if isinstance(value, bytes) else str(value).encode("utf-8")
        writer.write(raw[:size].ljust(size, b"\x00"))
        return
    raise AvroError(f"暂不支持写出 Avro 类型：{kind}")


def _pick_branch(schema: list, value: object) -> tuple[int, object]:
    if value is None:
        for i, branch in enumerate(schema):
            if branch == "null" or (isinstance(branch, dict) and branch.get("type") == "null"):
                return i, branch
        raise AvroError("Avro union 缺少 null 分支，无法写空值")
    for i, branch in enumerate(schema):
        kind = branch if isinstance(branch, str) else branch.get("type")
        if kind == "boolean" and isinstance(value, bool):
            return i, branch
        if kind in ("int", "long") and isinstance(value, int) and not isinstance(value, bool):
            return i, branch
        if kind in ("float", "double") and isinstance(value, (int, float)) \
                and not isinstance(value, bool):
            return i, branch
        if kind == "string" and isinstance(value, str):
            return i, branch
        if kind == "bytes" and isinstance(value, (bytes, bytearray)):
            return i, branch
        if kind in ("record", "map") and isinstance(value, dict):
            return i, branch
        if kind == "array" and isinstance(value, list):
            return i, branch
        if kind == "enum" and isinstance(value, str):
            return i, branch
    # 兜底：用第一个非 null 分支的字符串形态
    for i, branch in enumerate(schema):
        if branch != "null":
            return i, branch
    raise AvroError("Avro union 没有可用分支")


def _avro_name(name: str, used: set[str]) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "_", name or "field").strip("_") or "field"
    if not re.match(r"[A-Za-z_]", base):
        base = f"f_{base}"
    candidate = base
    i = 2
    while candidate.lower() in used:
        candidate = f"{base}_{i}"
        i += 1
    used.add(candidate.lower())
    return candidate


def _infer(values: list[object]) -> str:
    present = [v for v in values if v is not None]
    if not present:
        return "string"
    if all(isinstance(v, bool) for v in present):
        return "boolean"
    if all(isinstance(v, int) and not isinstance(v, bool) for v in present):
        return "int" if all(-2**31 <= v < 2**31 for v in present) else "long"
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in present):
        return "double"
    if all(isinstance(v, (bytes, bytearray)) for v in present):
        return "bytes"
    return "string"


def _coerce(value: object, kind: str) -> object:
    if value is None:
        return None
    if value == "" and kind != "string":
        return None
    if kind == "boolean":
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "y", "是")
    if kind in ("int", "long"):
        try:
            return int(float(value))
        except (TypeError, ValueError):
            return None
    if kind == "double":
        try:
            return float(value)
        except (TypeError, ValueError):
            return None
    if kind == "bytes":
        return value if isinstance(value, bytes) else str(value).encode("utf-8")
    return str(value)


def write_avro(headers: list[str], rows: list[list[object]],
               output: Path, codec: str = "deflate") -> None:
    if codec not in CODECS:
        raise AvroError(f"不支持的 Avro 压缩编码：{codec}")
    used: set[str] = set()
    fields = []
    kinds: list[str] = []
    for i, header in enumerate(headers):
        name = _avro_name(str(header), used)
        kind = _infer([row[i] if i < len(row) else None for row in rows])
        kinds.append(kind)
        fields.append({
            "name": name,
            "type": ["null", kind],
            "default": None,
            "label": str(header),
        })
    schema = {"type": "record", "name": "OmniFormTable", "fields": fields}

    table_writer = _Writer()
    for row in rows:
        for i, kind in enumerate(kinds):
            value = _coerce(row[i] if i < len(row) else None, kind)
            _encode(["null", kind], value, table_writer, {})
    payload = bytes(table_writer.buf)
    if codec == "deflate":
        compressor = zlib.compressobj(9, zlib.DEFLATED, -15)
        payload = compressor.compress(payload) + compressor.flush()
    elif codec == "bzip2":
        payload = bz2.compress(payload, 9)
    elif codec == "xz":
        payload = lzma.compress(payload)

    sync = secrets.token_bytes(16)
    meta = {
        "avro.schema": json.dumps(schema, ensure_ascii=False,
                                  separators=(",", ":")).encode("utf-8"),
        "avro.codec": codec.encode("ascii"),
    }
    header = _Writer()
    header.write(MAGIC)
    header.long(len(meta))
    for key, value in meta.items():
        header.string(key)
        header.bytes(value)
    header.long(0)
    header.write(sync)

    body = _Writer()
    if rows:
        body.long(len(rows))
        body.long(len(payload))
        body.write(payload)
        body.write(sync)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(bytes(header.buf) + bytes(body.buf))
