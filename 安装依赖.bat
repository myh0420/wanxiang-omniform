@echo off
chcp 65001 >nul
title 万象 OmniForm - 安装依赖
cd /d "%~dp0"

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
set "PIP_CACHE_DIR=%ROOT%.runtime\cache\pip"
if not exist "%TEMP%" mkdir "%TEMP%"
if not exist "%PIP_CACHE_DIR%" mkdir "%PIP_CACHE_DIR%"

echo.
echo   万象 OmniForm - 安装依赖
echo   所有依赖安装到工程内 .venv，不写系统临时目录
echo.

if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo   创建虚拟环境...
  call :CREATE_VENV
  if not exist "%ROOT%.venv\Scripts\python.exe" (
    echo.
    echo   虚拟环境创建失败。
    echo   请确认已安装 Python 3.10+ 并加入 PATH，
    echo   或设置 PYTHON 环境变量指向 python.exe 后重试。
    pause
    exit /b 1
  )
)

echo   正在安装 requirements.txt 中的依赖...
echo   首次安装含 pdf2docx 的传递依赖（约 130MB），网速慢时需耐心等待。
echo.
"%ROOT%.venv\Scripts\python.exe" -m pip install --no-cache-dir -r "%ROOT%requirements.txt"
if errorlevel 1 (
  echo.
  echo   依赖安装失败，请查看上方错误信息。
  pause
  exit /b 1
)

echo.
echo   验证依赖是否可导入...
"%ROOT%.venv\Scripts\python.exe" -c "import warnings; warnings.filterwarnings('ignore'); import PIL, pillow_heif, webview, pdf2docx, markdown, markdownify, bs4, openpyxl, xlrd, yaml, py7zr, brotli, lz4.frame, rarfile, pyzipper, cryptography; print('  Pillow    ', PIL.__version__); print('  pillow-heif', pillow_heif.__version__); print('  pywebview ', 'OK'); print('  pdf2docx  ', 'OK'); print('  markdown  ', markdown.__version__); print('  markdownify', 'OK'); print('  bs4       ', bs4.__version__); print('  openpyxl  ', openpyxl.__version__); print('  xlrd      ', xlrd.__version__); print('  PyYAML    ', yaml.__version__); print('  py7zr     ', py7zr.__version__); print('  Brotli    ', brotli.__version__); print('  LZ4       ', lz4.__version__); print('  rarfile   ', rarfile.__version__); print('  pyzipper  ', pyzipper.__version__); print('  crypto    ', cryptography.__version__)"
if errorlevel 1 (
  echo.
  echo   依赖验证失败，安装可能不完整。
  pause
  exit /b 1
)

echo.
echo   安装完成，所有依赖均已就绪。
echo   依赖清单：requirements.txt（Pillow / pillow-heif / pywebview / pdf2docx / markdown / markdownify / beautifulsoup4 / openpyxl / xlrd / PyYAML / py7zr / Brotli / lz4 / rarfile / cryptography / pyzipper）
echo   文档 docx→PDF 使用工程内 tools/libreoffice（随工程提供，无需安装）
pause
exit /b 0

:CREATE_VENV
rem 优先使用 PYTHON 环境变量指定的解释器（分发给他人时可自定义路径）
if defined PYTHON (
  "%PYTHON%" -m venv "%ROOT%.venv"
  exit /b 0
)
rem Windows 官方 Python 启动器，自动定位已装版本，不含本机用户名
where py >nul 2>&1
if not errorlevel 1 (
  py -3 -m venv "%ROOT%.venv"
  exit /b 0
)
python -m venv "%ROOT%.venv"
exit /b 0
