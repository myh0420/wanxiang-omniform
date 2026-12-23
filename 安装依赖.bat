@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem Keep this file pure ASCII. cmd.exe reads .bat using the console code page
rem (936 on Chinese Windows); UTF-8 Chinese bytes become garbage commands and
rem some GBK trail bytes are ")" or "&", which breaks if-blocks outright.
rem Chinese guidance lives in README.md and in the Python output.

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
set "PIP_CACHE_DIR=%ROOT%.runtime\cache\pip"
if not exist "%TEMP%" mkdir "%TEMP%" >nul 2>nul
if not exist "%PIP_CACHE_DIR%" mkdir "%PIP_CACHE_DIR%" >nul 2>nul

title OmniForm - Install dependencies
echo.
echo   OmniForm - install dependencies into the project .venv
echo   (nothing is written to the system temp directory)
echo.

if exist "%ROOT%.venv\Scripts\python.exe" goto have_venv
echo   Creating virtual environment ...
call :CREATE_VENV
if exist "%ROOT%.venv\Scripts\python.exe" goto have_venv
echo.
echo   [ERROR] Could not create .venv.
echo   Make sure Python 3.10+ is installed and on PATH,
echo   or set the PYTHON environment variable to python.exe.
pause
exit /b 1

:have_venv
echo   Installing packages from requirements.txt ...
echo   First run pulls pdf2docx dependencies (about 130 MB); be patient.
echo.
"%ROOT%.venv\Scripts\python.exe" -m pip install --no-cache-dir -r "%ROOT%requirements.txt"
if errorlevel 1 (
  echo.
  echo   [ERROR] pip install failed. See the messages above.
  pause
  exit /b 1
)

echo.
echo   Verifying imports ...
"%ROOT%.venv\Scripts\python.exe" -c "import warnings; warnings.filterwarnings('ignore'); import PIL, pillow_heif, webview, pdf2docx, markdown, markdownify, bs4, openpyxl, xlrd, yaml, py7zr, brotli, lz4.frame, rarfile, pyzipper, cryptography; print('  Pillow    ', PIL.__version__); print('  pillow-heif', pillow_heif.__version__); print('  pywebview ', 'OK'); print('  pdf2docx  ', 'OK'); print('  markdown  ', markdown.__version__); print('  markdownify', 'OK'); print('  bs4       ', bs4.__version__); print('  openpyxl  ', openpyxl.__version__); print('  xlrd      ', xlrd.__version__); print('  PyYAML    ', yaml.__version__); print('  py7zr     ', py7zr.__version__); print('  Brotli    ', brotli.__version__); print('  LZ4       ', lz4.__version__); print('  rarfile   ', rarfile.__version__); print('  pyzipper  ', pyzipper.__version__); print('  crypto    ', cryptography.__version__)"
if errorlevel 1 (
  echo.
  echo   [ERROR] Import check failed; the install may be incomplete.
  pause
  exit /b 1
)

echo.
echo   Done. All dependencies are ready.
echo   List: requirements.txt (Pillow / pillow-heif / pywebview / pdf2docx /
echo         markdown / markdownify / beautifulsoup4 / openpyxl / xlrd / PyYAML /
echo         py7zr / Brotli / lz4 / rarfile / cryptography / pyzipper)
echo   docx to PDF uses the bundled tools/libreoffice, no separate install.
pause
exit /b 0

:CREATE_VENV
rem Prefer the interpreter named by the PYTHON environment variable.
if defined PYTHON (
  "%PYTHON%" -m venv "%ROOT%.venv"
  exit /b 0
)
rem Official Windows launcher; resolves any installed version without user paths.
where py >nul 2>&1
if not errorlevel 1 (
  py -3 -m venv "%ROOT%.venv"
  exit /b 0
)
python -m venv "%ROOT%.venv"
exit /b 0
