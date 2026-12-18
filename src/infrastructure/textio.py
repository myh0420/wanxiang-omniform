"""文本文件编码探测与读写。

CSV/TSV、Markdown、HTML、TXT 共用同一套解码顺序：
UTF-16 BOM → UTF-8（含 BOM）→ GB18030 → Big5 → UTF-8 容错。
"""
from __future__ import annotations

from pathlib import Path


def decode_text(data: bytes) -> str:
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    for enc in ("utf-8-sig", "gb18030", "big5"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_text(path: Path) -> str:
    return decode_text(path.read_bytes())


def write_text(path: Path, text: str, *, bom: bool = False) -> None:
    encoding = "utf-8-sig" if bom else "utf-8"
    with open(path, "w", encoding=encoding, newline="\n") as f:
        f.write(text)
