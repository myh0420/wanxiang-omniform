"""一键打包：python scripts/build_exe.py

产物在 dist/OmniForm/。打包完成后需要手动把 tools/ 里用到的大件放到
dist/OmniForm/tools/ 下（FFmpeg / UnRAR / LibreOffice），否则对应域不可用，
设置页会显示缺失。
"""
from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC = ROOT / "packaging" / "omniform.spec"
DIST = ROOT / "dist" / "OmniForm"


def main() -> int:
    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("未安装 PyInstaller：.venv\\Scripts\\python.exe -m pip install pyinstaller")
        return 1

    cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(SPEC)]
    print("执行：", " ".join(cmd))
    proc = subprocess.run(cmd, cwd=ROOT)
    if proc.returncode != 0:
        return proc.returncode

    for name in ("tools", "README.md", "LICENSE"):
        src = ROOT / name
        if not src.exists():
            continue
        dest = DIST / name
        if src.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
        else:
            shutil.copy2(src, dest)
    (DIST / "data" / "output").mkdir(parents=True, exist_ok=True)
    print(f"\n完成：{DIST}")
    print("双击 OmniForm.exe 开桌面版；或用 OmniForm.exe --web --port 8766 开网页版。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
