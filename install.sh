#!/usr/bin/env bash
# 万象 OmniForm - 依赖安装（macOS / Linux）
# 用法: bash install.sh  或  chmod +x install.sh && ./install.sh
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
RUNTIME_TMP="$ROOT/.runtime/temp"
CACHE_DIR="$ROOT/.runtime/cache/pip"
mkdir -p "$RUNTIME_TMP" "$CACHE_DIR"

# 所有临时文件与 pip 缓存落工程内，不依赖系统临时目录
export TMPDIR="$RUNTIME_TMP"
export TEMP="$RUNTIME_TMP"
export TMP="$RUNTIME_TMP"
export PIP_CACHE_DIR="$CACHE_DIR"

echo ""
echo "  万象 OmniForm - 安装依赖（macOS / Linux）"
echo "  所有依赖安装到工程内 .venv，不污染系统 Python"
echo ""

# 自动寻找 Python（可用 PYTHON 环境变量指定）
PY="${PYTHON:-}"
if [ -z "$PY" ]; then
  for candidate in python3 python; do
    if command -v "$candidate" >/dev/null 2>&1; then
      PY="$(command -v "$candidate")"
      break
    fi
  done
fi
if [ -z "$PY" ]; then
  echo "  未找到 python3，请先安装 Python 3.10 或更高版本："
  echo "    macOS       : brew install python  或  python.org 下载安装包"
  echo "    Ubuntu/Debian: sudo apt install python3 python3-venv python3-pip"
  echo "    Fedora      : sudo dnf install python3 python3-pip"
  exit 1
fi

VERSION="$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')"
echo "  使用 Python $VERSION  ($PY)"
if ! "$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 10) else 1)'; then
  echo "  需要 Python 3.10 或更高版本，当前为 $VERSION"
  exit 1
fi

VPY="$ROOT/.venv/bin/python"
if [ ! -x "$VPY" ]; then
  echo "  创建虚拟环境..."
  if ! "$PY" -m venv "$ROOT/.venv"; then
    echo "  虚拟环境创建失败。Ubuntu/Debian 请先装 python3-venv。"
    exit 1
  fi
fi

echo "  正在安装 requirements.txt 中的依赖..."
echo "  首次安装含 pdf2docx 的传递依赖（约 130MB），请耐心等待。"
echo ""
if ! "$VPY" -m pip install --no-cache-dir -r "$ROOT/requirements.txt"; then
  echo ""
  echo "  依赖安装失败，请查看上方错误信息。"
  exit 1
fi

echo ""
echo "  验证依赖是否可导入..."
if ! "$VPY" -c "import warnings; warnings.filterwarnings('ignore'); import PIL, pillow_heif, webview, pdf2docx, markdown, markdownify, bs4, openpyxl, xlrd, yaml, py7zr, brotli, lz4.frame, rarfile, pyzipper, cryptography; print('  Pillow    ', PIL.__version__); print('  pillow-heif', pillow_heif.__version__); print('  pywebview ', 'OK'); print('  pdf2docx  ', 'OK'); print('  markdown  ', markdown.__version__); print('  markdownify', 'OK'); print('  bs4       ', bs4.__version__); print('  openpyxl  ', openpyxl.__version__); print('  xlrd      ', xlrd.__version__); print('  PyYAML    ', yaml.__version__); print('  py7zr     ', py7zr.__version__); print('  Brotli    ', brotli.__version__); print('  LZ4       ', lz4.__version__); print('  rarfile   ', rarfile.__version__); print('  pyzipper  ', pyzipper.__version__); print('  crypto    ', cryptography.__version__)"; then
  echo "  依赖验证失败，安装可能不完整。"
  exit 1
fi

if [ "$(uname -s)" = "Linux" ]; then
  echo ""
  echo "  Linux 桌面版提示：pywebview 需要系统 WebKit 支持，若桌面版启动失败请安装："
  echo "    Ubuntu/Debian: sudo apt install libgtk-3-0 libwebkit2gtk-4.1-0"
  echo "    Fedora      : sudo dnf install gtk3 webkit2gtk4.1"
fi

if [ "$(uname -s)" = "Darwin" ] || [ "$(uname -s)" = "Linux" ]; then
  echo ""
  echo "  RAR 解压提示：Windows 版已内置 tools/unrar/UnRAR.exe；"
  echo "  本平台请安装 unrar 或 unar（如 macOS: brew install unar；Ubuntu: sudo apt install unrar），"
  echo "  或把对应平台的 unrar 可执行文件放到 tools/unrar/，也可用环境变量 UNRAR_PATH 指定。"
  echo "  ZIP / 7Z / TAR 系列解压不需要任何外部工具。"
  echo ""
  echo "  docx → PDF 提示：Windows 版已内置 tools/libreoffice/；"
  echo "  本平台请安装 LibreOffice（如 macOS: brew install --cask libreoffice；"
  echo "  Ubuntu/Debian: sudo apt install libreoffice-writer），"
  echo "  或用环境变量 SOFFICE_PATH 指向 soffice 可执行文件。PDF → docx 不依赖 LibreOffice。"
fi

echo ""
echo "  安装完成，所有依赖均已就绪。"
echo "  启动网页版: bash 启动-网页版.sh"
echo "  启动桌面版: bash 启动-桌面版.sh"
