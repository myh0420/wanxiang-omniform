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
echo   正在启动网页版，浏览器将自动打开...
echo   服务地址: http://127.0.0.1:8766
echo   关闭此窗口即可停止服务
echo.

start "" http://127.0.0.1:8766
"%ROOT%.venv\Scripts\python.exe" "%ROOT%src\interfaces\web_api.py"
pause
