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
EXE = "OmniForm.exe" if os.name == "nt" else "OmniForm"
CLI_EXE = "OmniForm-cli.exe" if os.name == "nt" else "OmniForm-cli"

sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from redact_audit import audit_paths, package_files  # noqa: E402

from version import __version__  # noqa: E402

# Windows CI 控制台可能是 cp1252，中文进度会直接抛 UnicodeEncodeError。
for _stream in (sys.stdout, sys.stderr):
    try:
        _stream.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass


def _copy_tools(dest_root: Path) -> None:
    """复制 tools/，跳过按需下载的 LibreOffice 大件。"""
    src = ROOT / "tools"
    if not src.exists():
        return
    dest = dest_root / "tools"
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


def _copy_docs(dest_root: Path) -> None:
    for name in ("README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        src = ROOT / name
        if src.exists():
            shutil.copy2(src, dest_root / name)


def _make_macos_app() -> Path:
    """把 onedir 目录包成最小可用的 `.app`，不依赖 PyInstaller BUNDLE。

    `Contents/MacOS` 保留可执行文件与 tools；`Contents/Frameworks` 放 PyInstaller
    的 `_internal`（引导器从这里找 Python）。`paths.py` 会把可写数据放到
    ~/Library/Application Support/OmniForm，避免写应用包。
    """
    app = ROOT / "dist" / "OmniForm.app"
    contents = app / "Contents"
    macos = contents / "MacOS"
    frameworks = contents / "Frameworks"
    resources = contents / "Resources"
    if app.exists():
        shutil.rmtree(app)
    macos.mkdir(parents=True, exist_ok=True)
    frameworks.mkdir(parents=True, exist_ok=True)
    resources.mkdir(parents=True, exist_ok=True)
    # PyInstaller 的 macOS 引导器从 Contents/Frameworks 找 Python 与 _MEIPASS；
    # 可执行文件和随包 tools 留在 Contents/MacOS。
    for child in DIST.iterdir():
        if child.name == "_internal":
            for sub in child.iterdir():
                shutil.move(str(sub), str(frameworks / sub.name))
            child.rmdir()
        else:
            shutil.move(str(child), str(macos / child.name))
    DIST.rmdir()
    _copy_docs(resources)
    # .app 的图标只能来自 Contents/Resources 里的 .icns；没有就沿用系统默认图标
    icns = ROOT / "packaging" / "omniform.icns"
    icon_line = ""
    if icns.is_file():
        shutil.copy2(icns, resources / "omniform.icns")
        icon_line = "\n  <key>CFBundleIconFile</key><string>omniform.icns</string>"
    plist = f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" \
"http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>CFBundleDevelopmentRegion</key><string>zh_CN</string>
  <key>CFBundleDisplayName</key><string>万象 OmniForm</string>
  <key>CFBundleExecutable</key><string>OmniForm</string>
  <key>CFBundleIdentifier</key><string>com.myh0420.omniform</string>
  <key>CFBundleInfoDictionaryVersion</key><string>6.0</string>
  <key>CFBundleName</key><string>OmniForm</string>
  <key>CFBundlePackageType</key><string>APPL</string>
  <key>CFBundleShortVersionString</key><string>{__version__}</string>
  <key>CFBundleVersion</key><string>{__version__}</string>{icon_line}
  <key>LSMinimumSystemVersion</key><string>11.0</string>
  <key>NSHighResolutionCapable</key><true/>
</dict>
</plist>
"""
    (contents / "Info.plist").write_text(plist, encoding="utf-8")
    return app


def _redact_gate(root: Path) -> None:
    """出包前的脱敏闸门：随包文本不许带凭据、用户名路径、邮箱、手机号。

    README / LICENSE / 品牌资源都会被复制进安装包，任何一处带上了本机用户名或
    示例里的真实信息，都会跟着包发到外网——发出去的包收不回来，所以宁可中止。
    """
    exempted: list[str] = []
    findings = audit_paths(package_files(root), exempted)
    if not findings:
        print("脱敏自查：包内文本通过")
        if exempted:
            print(f"  第三方引擎文档 {len(set(exempted))} 个：只查凭据/本机路径/手机号，"
                  f"厂商邮箱按原厂文本放过")
        return
    for item in findings:
        print("  " + item.as_text())
    raise SystemExit(f"打包中止：{root} 里有 {len(findings)} 处需要脱敏（值已打码）")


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
            _copy_tools(DIST)
        elif src.is_dir():
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(src, dest)
        else:
            shutil.copy2(src, dest)
    (DIST / "data" / "output").mkdir(parents=True, exist_ok=True)
    _redact_gate(DIST)

    if sys.platform == "darwin":
        app = _make_macos_app()
        _redact_gate(app)
        print(f"\n完成：{app}")
        print("双击 OmniForm.app 开桌面版；也可运行 Contents/MacOS/OmniForm --web")
        print(f"命令行使用 Contents/MacOS/{CLI_EXE}（convert / targets / watch）。")
        print("用户数据写在 ~/Library/Application Support/OmniForm。")
        return 0

    print(f"\n完成：{DIST}")
    print(f"运行 {EXE} 开桌面版；或用 {EXE} --web --port 8766 开网页版。")
    print(f"命令行使用 {CLI_EXE}（convert / targets / watch）。")
    print("LibreOffice 不随包分发，首次 docx → PDF 时在设置页按需下载。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
