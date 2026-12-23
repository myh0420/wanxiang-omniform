@echo off
chcp 65001 >nul
title 万象 OmniForm - 网页版
cd /d "%~dp0"

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
set "PIP_CACHE_DIR=%ROOT%.runtime\cache\pip"
if not exist "%TEMP%" mkdir "%TEMP%"

echo.
echo   万象 OmniForm
echo   万般格式，一键万象
echo.
echo   正在启动网页版：端口被占会自动换一个，就绪后自动打开浏览器。
echo.

if not exist "%ROOT%.venv\Scripts\python.exe" (
  echo   [错误] 没找到 .venv，请先双击「安装依赖.bat」。
  echo.
  pause
  exit /b 2
)

"%ROOT%.venv\Scripts\python.exe" "%ROOT%scripts\serve.py" --port 8766
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo   [错误] 启动失败，退出码 %CODE%，上面一行是原因。
)
echo.
pause
exit /b %CODE%
