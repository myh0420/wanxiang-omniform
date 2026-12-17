"""构建 Windows 安装器：调用 Inno Setup 的 ISCC 编译 packaging/omniform.iss。

前置：
1. 先运行 `python scripts/build_exe.py` 生成 `dist/OmniForm`；
2. 安装 Inno Setup 6/7，或把 `ISCC.exe` 放到 `.tools/InnoSetup/`，
   也可用环境变量 `INNO_SETUP_ISCC` 指定。

用法：
    python scripts/build_installer.py
    python scripts/build_installer.py --version 1.0.1
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist" / "OmniForm"
ISS = ROOT / "packaging" / "omniform.iss"
LOG = ROOT / "data" / "output" / "installer-build.log"


def project_version() -> str:
    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'^version\s*=\s*"([^"]+)"', text, re.MULTILINE)
    return match.group(1) if match else "1.0.0"


def find_iscc() -> Path | None:
    env = os.environ.get("INNO_SETUP_ISCC")
    candidates = [
        Path(env) if env else None,
        ROOT / ".tools" / "InnoSetup" / "ISCC.exe",
        Path(shutil.which("ISCC.exe") or ""),
        Path(shutil.which("iscc") or ""),
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 7\ISCC.exe"),
    ]
    for candidate in candidates:
        if candidate and candidate.is_file():
            return candidate
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description="构建万象 OmniForm Windows 安装器")
    parser.add_argument("--version", default=project_version(), help="安装器版本号")
    parser.add_argument("--iscc", default="", help="ISCC.exe 路径（覆盖自动查找）")
    args = parser.parse_args()

    if not (DIST / "OmniForm.exe").is_file():
        print(f"缺少打包产物：{DIST / 'OmniForm.exe'}")
        print("请先运行：python scripts\\build_exe.py")
        return 2
    if not ISS.is_file():
        print(f"缺少安装脚本：{ISS}")
        return 2

    iscc = Path(args.iscc) if args.iscc else find_iscc()
    if iscc is None:
        print("未找到 Inno Setup 的 ISCC.exe。")
        print("可安装 Inno Setup，或放到 .tools\\InnoSetup\\ISCC.exe，")
        print("或设置环境变量 INNO_SETUP_ISCC。")
        return 2

    LOG.parent.mkdir(parents=True, exist_ok=True)
    output = ROOT / "dist" / f"OmniForm-Setup-{args.version}.exe"
    if output.exists():
        output.unlink()

    cmd = [
        str(iscc),
        f"/DMyAppVersion={args.version}",
        str(ISS),
    ]
    print("执行：", " ".join(f'"{c}"' if " " in c else c for c in cmd))
    proc = subprocess.run(
        cmd, cwd=ROOT, text=True, encoding="utf-8", errors="replace",
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=1800,
    )
    LOG.write_text(proc.stdout or "", encoding="utf-8", errors="replace")
    print(proc.stdout or "")
    if proc.returncode != 0:
        print(f"ISCC 失败，返回码 {proc.returncode}；完整日志：{LOG}")
        return proc.returncode
    if not output.is_file():
        print(f"ISCC 返回成功，但没有找到产物：{output}")
        return 3

    size_mb = output.stat().st_size / 1024 / 1024
    print(f"完成：{output}（{size_mb:.1f} MB）")
    if output.stat().st_size == 0:
        print("安装器是空文件，构建失败")
        return 3

    print("提示：当前未签名。要签名可设置 OMNIFORM_SIGN_CERT / OMNIFORM_SIGN_PASSWORD 后用 signtool 处理。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
