"""压缩归档域：文件名编码统一与路径安全。

跨平台乱码的根源：老 Windows 压缩包用 GBK 存中文名且不置 UTF-8 标记
（general purpose bit 11），Mac/Linux 按 UTF-8 或 CP437 解读就乱码。
所有编码与路径安全逻辑集中在这一个文件里，不散落到引擎与接口。
"""
from __future__ import annotations

import zipfile

UTF8_FLAG = 0x800

# 解码候选顺序：UTF-8 → GB18030（GBK 超集）→ Big5 → Shift-JIS → EUC-KR
_FALLBACK_ENCODINGS = ("utf-8", "gb18030", "big5", "shift_jis", "euc-kr")


def decode_zip_name(info: zipfile.ZipInfo) -> str:
    """还原 ZIP 条目文件名。

    - 有 UTF-8 标记（bit 11）：按 UTF-8 读到的就是真名，直接用；
    - 无标记：zipfile 已按 cp437 解成字符串，回编码成原始字节再探测真实编码。
    """
    if info.flag_bits & UTF8_FLAG:
        return info.filename
    try:
        raw = info.filename.encode("cp437")
    except UnicodeEncodeError:
        return info.filename
    for encoding in _FALLBACK_ENCODINGS:
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return info.filename


def is_macos_junk(name: str) -> bool:
    """Mac 元数据条目：__MACOSX 目录、._* AppleDouble、.DS_Store。"""
    parts = name.replace("\\", "/").split("/")
    if "__MACOSX" in parts:
        return True
    base = parts[-1] if parts else name
    return base == ".DS_Store" or base.startswith("._")


def safe_parts(name: str) -> list[str] | None:
    """把条目路径规整成安全分段。

    绝对路径、盘符路径、含 `..` 的条目返回 None（防 Zip Slip 路径穿越）。
    """
    raw = name.replace("\\", "/")
    if raw.startswith("/"):
        return None
    parts: list[str] = []
    for part in raw.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            return None
        if len(part) == 2 and part[1] == ":":
            return None   # Windows 盘符，如 C:
        parts.append(part)
    return parts or None
