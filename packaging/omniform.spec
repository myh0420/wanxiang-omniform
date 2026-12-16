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
    datas=[(str(ROOT / "web"), "web")],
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

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="OmniForm",
)
