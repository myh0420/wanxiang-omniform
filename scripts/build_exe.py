"""一键打包：python scripts/build_exe.py

产物在 dist/OmniForm/。打包会复制 FFmpeg / UnRAR 到 dist/OmniForm/tools/；
LibreOffice 不随包分发，首次 docx → PDF 时在设置页按需下载。
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "omniform.spec"
DIST = ROOT / "dist" / "OmniForm"

# Windows CI 控制台可能是 cp1252，中文进度会直接抛 UnicodeEncodeError。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("未安装 PyInstaller：.venv\\Scripts\\python.exe -m pip install pyinstaller")
        return 1

    # 构建缓存和临时目录默认落在项目 .runtime（E 盘），不污染系统 C 盘。
    runtime = ROOT / ".runtime"
    cache = runtime / "pyinstaller"
    temp = runtime / "temp" / "pyinstaller"
    cache.mkdir(parents=True, exist_ok=True)
    temp.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["PYINSTALLER_CONFIG_DIR"] = (
        os.environ.get("PYINSTALLER_CONFIG_DIR") or str(cache))
    build_temp = os.environ.get("OMNIFORM_BUILD_TEMP") or str(temp)
    env["TEMP"] = build_temp
    env["TMP"] = build_temp

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]
    print("执行：", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=ROOT, env=env)
    if proc.returncode != 0:
        return proc.returncode

    for name in ("tools", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        src = ROOT / name
        if not src.exists():
            continue
        dest = DIST / name
        if name == "tools":
            # LibreOffice 约 1.6GB，不再随包分发；首次使用时由设置页按需下载
            if dest.exists():
                shutil.rmtree(dest)
            dest.mkdir(parents=True, exist_ok=True)
            for child in src.iterdir():
                if (child.name == "libreoffice"
                        or child.name.startswith(".libreoffice-")
                        or child.name.startswith("lo-broken")):
                    continue
                target = dest / child.name
                if child.is_dir():
                    shutil.copytree(child, target)
                else:
                    shutil.copy2(child, target)
        elif src.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
        else:
            shutil.copy2(src, dest)
    (DIST / "data" / "output").mkdir(parents=True, exist_ok=True)
    print(f"\n完成：{DIST}")
    print("双击 OmniForm.exe 开桌面版；或用 OmniForm.exe --web --port 8766 开网页版。")
    print("命令行使用 OmniForm-cli.exe（convert / targets / watch）。")
    print("LibreOffice 不随包分发，首次 docx → PDF 时在设置页按需下载。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
