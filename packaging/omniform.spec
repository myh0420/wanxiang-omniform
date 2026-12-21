# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：产出 onedir（便于用户放/换外部引擎）。

约定：
- 前端 web/ 作为只读资源打进 _internal/web（源码里由 paths.RESOURCE_ROOT 定位）。
- data/、.runtime/、tools/ 不打进包，运行时在 exe 同级目录读写，方便替换 FFmpeg 等大件。
- 打包前请确认 requirements.txt 已装好；pdf2docx 的 numpy/opencv 会被带上，
  包体较大（约 300–500MB），这是文档域能力的代价。
"""
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_dynamic_libs

ROOT = Path(SPECPATH).parent

# 只收集当前平台真正可用的桌面后端；Linux 没装 GTK 时仍可构建 Web/CLI 包。
_WEBVIEW_PLATFORMS = {
    "win32": ["webview.platforms.winforms", "webview.platforms.edgechromium"],
    "darwin": ["webview.platforms.cocoa"],
}
PLATFORM_HIDDEN = list(_WEBVIEW_PLATFORMS.get(sys.platform, []))
if sys.platform.startswith("linux"):
    try:
        import gi  # noqa: F401
        PLATFORM_HIDDEN += ["webview.platforms.gtk"]
    except ImportError:
        pass

a = Analysis(
    [str(ROOT / "src" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=collect_dynamic_libs("pillow_heif"),
    datas=[(str(ROOT / "web"), "web"),
           (str(ROOT / "locales"), "locales"),
           (str(ROOT / "src" / "resources"), "resources")],
    hiddenimports=[
        *PLATFORM_HIDDEN,
        "pillow_heif",
        "OpenEXR",
        "Imath",
        "xlrd",
        "xlwt",
        "pypdf",
        "fontTools",
        "fontTools.subset",
        "fontTools.ttLib",
        "markdown",
        "markdown.extensions",
        "markdown.extensions.tables",
        "markdown.extensions.fenced_code",
        "markdown.extensions.sane_lists",
        "markdownify",
        "bs4",
        "soupsieve",
        "openpyxl",
        "pptx",
        "lxml",
        "lxml.etree",
        "psd_tools",
        "psd_tools.api",
        "psd_tools.compression",
        "yaml",
        "brotli",
        "lz4",
        "lz4.frame",
        "compression.zstd",
        "cryptography",
        "cryptography.hazmat.primitives.asymmetric.ed25519",
        # Windows 内置 OCR（Windows.Media.Ocr）：纯投影，体积小，打包版默认后端
        "winrt.windows.media.ocr",
        "winrt.windows.graphics.imaging",
        "winrt.windows.storage",
        "winrt.windows.storage.streams",
        "winrt.windows.globalization",
        "winrt.windows.foundation",
        "winrt.windows.foundation.collections",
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
        # GPL-3.0 可选依赖，主包不打包；需要 MSG 请用源码环境自行安装
        "extract_msg",
        # 可选引擎（PyArrow / JPEG XL），设置页按需下载；开发环境装了也不打进主包
        "pyarrow",
        "pillow_jxl",
        # OCR 可选高精度后端：约 200 MB，不进主包，源码环境按需 pip install
        "rapidocr_onnxruntime",
        "onnxruntime",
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
           (str(ROOT / "locales"), "locales"),
           (str(ROOT / "src" / "resources"), "resources")],
    hiddenimports=[
        "pillow_heif",
        "OpenEXR",
        "Imath",
        "pdf2docx",
        "fitz",
        "openpyxl",
        "pptx",
        "lxml",
        "lxml.etree",
        "psd_tools",
        "psd_tools.api",
        "psd_tools.compression",
        "xlrd",
        "xlwt",
        "pypdf",
        "fontTools",
        "fontTools.subset",
        "fontTools.ttLib",
        "markdown",
        "markdown.extensions",
        "markdown.extensions.tables",
        "markdown.extensions.fenced_code",
        "markdown.extensions.sane_lists",
        "markdownify",
        "bs4",
        "soupsieve",
        "py7zr",
        "yaml",
        "rarfile",
        "pyzipper",
        "brotli",
        "lz4",
        "lz4.frame",
        "compression.zstd",
        "cryptography",
        "cryptography.hazmat.primitives.asymmetric.ed25519",
        # Windows 内置 OCR（Windows.Media.Ocr）：纯投影，体积小，打包版默认后端
        "winrt.windows.media.ocr",
        "winrt.windows.graphics.imaging",
        "winrt.windows.storage",
        "winrt.windows.storage.streams",
        "winrt.windows.globalization",
        "winrt.windows.foundation",
        "winrt.windows.foundation.collections",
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
        # GPL-3.0 可选依赖，主包不打包；需要 MSG 请用源码环境自行安装
        "extract_msg",
        # 可选引擎（PyArrow / JPEG XL），设置页按需下载；开发环境装了也不打进主包
        "pyarrow",
        "pillow_jxl",
        # OCR 可选高精度后端：约 200 MB，不进主包，源码环境按需 pip install
        "rapidocr_onnxruntime",
        "onnxruntime",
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
