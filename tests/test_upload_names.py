"""上传文件名解析：不只有浏览器一种写法。

真机撞到过两类：PowerShell 的 Invoke-WebRequest 写 `name=target`（无引号）并把
中文名编成 RFC 2047，后端只认 `name="..."` 就报「缺少字段名」；编码词被当文件名
用又会在 Windows 上写盘失败（Invalid argument）。这里把三种写法都钉住。
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from interfaces.web_api import (  # noqa: E402
    APIHandler,
    _decode_rfc2047,
    _sanitize_segment,
)

PARSE = APIHandler._parse_disposition


def test_quoted_names_from_browser() -> None:
    header = (b'Content-Disposition: form-data; name="file"; '
              b'filename="report.csv"')
    assert PARSE(header) == ("file", "report.csv")


def test_unquoted_name_from_powershell() -> None:
    header = (b"Content-Type: text/plain; charset=utf-8\r\n"
              b"Content-Disposition: form-data; name=target")
    assert PARSE(header) == ("target", None)


def test_rfc2047_filename_is_decoded() -> None:
    header = (b'Content-Disposition: form-data; name="file"; '
              b'filename="=?utf-8?B?5qC35L6LLeWOhuWPsi5jc3Y=?="')
    name, filename = PARSE(header)
    assert name == "file"
    assert filename == "样例-历史.csv"


def test_rfc5987_filename_is_decoded() -> None:
    header = (b"Content-Disposition: form-data; name=file; "
              b"filename*=UTF-8''%E6%A0%B7%E4%BE%8B.csv")
    assert PARSE(header) == ("file", "样例.csv")


def test_name_is_not_confused_with_filename() -> None:
    """`name` 不能吃到 `filename=`，`filename` 也别吃 `filename*=`。"""
    header = b'Content-Disposition: form-data; filename="x.csv"'
    assert PARSE(header) == (None, "x.csv")


def test_sanitize_keeps_name_usable_on_windows() -> None:
    assert _sanitize_segment("a:b?.csv") == "a_b_.csv"
    assert _sanitize_segment("..") == "file"
    assert _sanitize_segment("   ") == "file"
    assert _sanitize_segment("正常名字.csv") == "正常名字.csv"


def test_decode_rfc2047_keeps_plain_text() -> None:
    assert _decode_rfc2047("plain.csv") == "plain.csv"
