# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：产出 onedir（便于用户放/换外部引擎）。

约定：
- 前端 web/ 作为只读资源打进 _internal/web（源码里由 paths.RESOURCE_ROOT 定位）。
- data/、.runtime/、tools/ 不打进包，运行时在 exe 同级目录读写，方便替换 FFmpeg 等大件。
- 打包前请确认 requirements.txt 已装好；pdf2docx 的 numpy/opencv 会被带上，
  包体较大（约 300–500MB），这是文档域能力的代价。
"""
from pathlib import Path

from PyInstaller.utils.hooks import collect_dynamic_libs

ROOT = Path(SPECPATH).parent

a = Analysis(
    [str(ROOT / "src" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=collect_dynamic_libs("pillow_heif"),
    datas=[(str(ROOT / "web"), "web"),
           (str(ROOT / "src" / "resources"), "resources")],
    hiddenimports=[
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
        "pillow_heif",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pytest",
        "PyInstaller",
        "IPython",
        "notebook",
    ],
    noarchive=False,
)

pyz = PYZ(a.pure)

# 命令行版单独分析：它不加载桌面壳，但需要所有转换插件。
# 这样 GUI 入口可以保持 console=False，CLI 产物仍有真实 stdout/stderr。
a_cli = Analysis(
    [str(ROOT / "src" / "cli_launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=[],
    datas=[(str(ROOT / "web"), "web"),
           (str(ROOT / "src" / "resources"), "resources")],
    hiddenimports=[
        "pillow_heif",
        "pdf2docx",
        "fitz",
        "openpyxl",
        "py7zr",
        "rarfile",
        "pyzipper",
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "matplotlib",
        "pytest",
        "PyInstaller",
        "IPython",
        "notebook",
    ],
    noarchive=False,
)
pyz_cli = PYZ(a_cli.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OmniForm",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
)

exe_cli = EXE(
    pyz_cli,
    a_cli.scripts,
    a.binaries,
    a.datas,
    [],
    exclude_binaries=True,
    name="OmniForm-cli",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=True,
    disable_windowed_traceback=False,
)

coll = COLLECT(
    exe,
    exe_cli,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="OmniForm",
)
