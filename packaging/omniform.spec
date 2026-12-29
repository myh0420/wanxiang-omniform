# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller 打包配置：产出 onedir（便于用户放/换外部引擎）。

约定：
- 前端 web/ 作为只读资源打进 _internal/web（源码里由 paths.RESOURCE_ROOT 定位）。
- data/、.runtime/、tools/ 不打进包，运行时在 exe 同级目录读写，方便替换 FFmpeg 等大件。
- 打包前请确认 requirements.txt 已装好；pdf2docx 的 numpy/opencv 会被带上，
  包体较大（约 300–500MB），这是文档域能力的代价。
"""
from importlib.util import find_spec
from pathlib import Path
import sys

from PyInstaller.utils.hooks import collect_dynamic_libs

ROOT = Path(SPECPATH).parent

# 品牌图标：Windows/Linux 给 exe 嵌 .ico；macOS 只认 .icns（Pillow 从同一张
# 512 PNG 生成，见 packaging/omniform.icns）。缺文件就让 ICON=None，别让打包挂掉。
_ICO = ROOT / "src" / "resources" / "brand" / "logo.ico"
_ICNS = ROOT / "packaging" / "omniform.icns"
_ICON_FILE = _ICNS if sys.platform == "darwin" else _ICO
ICON = str(_ICON_FILE) if _ICON_FILE.is_file() else None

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

# 托盘：pystray 按平台动态 import 后端模块，静态分析看不到 —— 显式列出来，
# 否则打包版会出现「源码能挂托盘、安装版没有」。缺 pystray 就整块不加。
#
# 这里只「查装没装」，绝不 import pystray：它的 __init__ 会立刻探测后端，
# 在没装 AppIndicator typelib 的 Linux 构建机上直接抛
# ValueError('Namespace AppIndicator3 not available')，抛的不是 ImportError，
# 会把整个 spec 打断、Linux 包直接构建失败。改成看文件系统。
_TRAY_PLATFORMS = {
    "win32": ["pystray._win32"],
    "darwin": ["pystray._darwin"],
}
TRAY_HIDDEN: list[str] = []
_TRAY_SPEC = find_spec("pystray")
if _TRAY_SPEC is not None and _TRAY_SPEC.origin:
    _have = {p.stem for p in Path(_TRAY_SPEC.origin).parent.glob("*.py")}
    _wanted = list(_TRAY_PLATFORMS.get(sys.platform, []))
    if sys.platform.startswith("linux"):
        # X11 后端不依赖 gi；AppIndicator/GTK 后端要先有 PyGObject 才值得打进去。
        _wanted.append("pystray._xorg")
        if find_spec("gi") is not None:
            _wanted += ["pystray._appindicator", "pystray._gtk"]
    # 后端模块按平台只留实际存在的：Linux 包不该塞 _win32，win 包不该塞 _xorg。
    TRAY_HIDDEN = ["pystray"] + [m for m in _wanted if m.split(".")[-1] in _have]

a = Analysis(
    [str(ROOT / "src" / "launcher.py")],
    pathex=[str(ROOT / "src")],
    binaries=collect_dynamic_libs("pillow_heif"),
    datas=[(str(ROOT / "web"), "web"),
           (str(ROOT / "locales"), "locales"),
           (str(ROOT / "src" / "resources"), "resources")],
    hiddenimports=[
        *PLATFORM_HIDDEN,
        *TRAY_HIDDEN,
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


def _merge_unique(*groups):
    """把多份 binaries / datas 合并去重（按目标路径）。

    GUI 与 CLI 的 Analysis 集合不同：CLI 多出 pdf2docx / fitz / py7zr /
    rarfile / pyzipper 等只在命令行用到的二进制。以前这些靠 EXE 参数把
    binaries 塞进 exe 本体来解决，结果 CLI 的 exe 内嵌了一份 TOC，
    Linux 引导器据此判定为「需要解包到临时目录」，而 exclude_binaries=True
    又不带文件，于是 CLI 一启动就报 libpython3.12.so.1.0 打不开。
    改为两侧都进 COLLECT，exe 只留脚本与 PYZ。
    """
    seen: set[str] = set()
    merged = []
    for group in groups:
        for entry in group:
            dest = entry[0]
            if dest in seen:
                continue
            seen.add(dest)
            merged.append(entry)
    return merged

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="OmniForm",
    icon=ICON,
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
    [],
    exclude_binaries=True,
    name="OmniForm-cli",
    icon=ICON,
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
    _merge_unique(a.binaries, a_cli.binaries),
    _merge_unique(a.datas, a_cli.datas),
    strip=False,
    upx=False,
    name="OmniForm",
)
