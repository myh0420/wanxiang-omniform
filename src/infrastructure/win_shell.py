"""Windows PowerShell 子进程环境修正。

某些受管环境（包括部分沙箱和打包器）会把 PSModulePath 写成含
`%ProgramFiles%` 的未展开值，导致 powershell.exe 找不到
Microsoft.PowerShell.Security/Management 等内置模块。这里把系统标准
模块目录补到最前面，同时保留用户已有路径。
"""
from __future__ import annotations

import os
from pathlib import Path

WINDOWS_POWERSHELL_MODULES = (
    r"C:\Windows\System32\WindowsPowerShell\v1.0\Modules",
    r"C:\Program Files\WindowsPowerShell\Modules",
    r"C:\Program Files (x86)\WindowsPowerShell\Modules",
)


def powershell_env() -> dict[str, str]:
    env = dict(os.environ)
    parts: list[str] = []
    for raw in str(env.get("PSModulePath", "")).split(";"):
        value = os.path.expandvars(raw.strip())
        if value and value not in parts:
            parts.append(value)
    for value in WINDOWS_POWERSHELL_MODULES:
        if Path(value).is_dir() and value not in parts:
            parts.insert(0, value)
    env["PSModulePath"] = ";".join(parts)
    return env
