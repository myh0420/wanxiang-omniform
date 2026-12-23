"""启动脚本编码回归：Windows 批处理必须是纯 ASCII。

cmd.exe 按控制台代码页（中文 Windows 是 936）解析 .bat。文件若以 UTF-8
保存中文，字节会被当成 GBK 解释，轻则变成乱码命令，重则因为 GBK 尾字节
正好是 `)` 或 `&` 而破坏 if 块结构，整段脚本执行失败。
"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_bat_files_are_pure_ascii() -> None:
    bats = sorted(ROOT.glob("*.bat"))
    assert bats, "工程根目录应有启动用的 .bat"
    for path in bats:
        raw = path.read_bytes()
        offenders = [(i, b) for i, b in enumerate(raw) if b > 127]
        assert not offenders, (
            f"{path.name} 含 {len(offenders)} 个非 ASCII 字节，"
            f"首个位置 {offenders[0][0] if offenders else -1}；"
            "cmd 会按 936 解析导致命令错乱，中文提示请交给 Python 输出"
        )


def test_bat_files_switch_code_page_and_exit() -> None:
    for path in sorted(ROOT.glob("*.bat")):
        text = path.read_text(encoding="ascii")
        assert "chcp 65001" in text, f"{path.name} 缺少 chcp 65001"
        assert "exit /b" in text, f"{path.name} 缺少 exit /b"
        assert text.startswith("@echo off"), f"{path.name} 应以 @echo off 开头"


def test_bat_files_use_crlf() -> None:
    """cmd 对裸 LF 的 .bat 支持不稳（尤其 goto/call），仓库里统一 CRLF。"""
    for path in sorted(ROOT.glob("*.bat")):
        raw = path.read_bytes()
        lf = raw.count(b"\n")
        crlf = raw.count(b"\r\n")
        assert lf == crlf, f"{path.name} 存在裸 LF 行尾：LF={lf} CRLF={crlf}"


def test_shell_launchers_are_utf8() -> None:
    for path in sorted(ROOT.glob("*.sh")):
        text = path.read_text(encoding="utf-8")
        assert text.startswith("#!"), f"{path.name} 缺少 shebang"
