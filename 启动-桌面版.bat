@echo off
chcp 65001 >nul
title 万象 OmniForm - 桌面版
cd /d "%~dp0"

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
if not exist "%TEMP%" mkdir "%TEMP%"

echo.
echo   万象 OmniForm
echo   正在启动桌面版...
echo.

"%ROOT%.venv\Scripts\python.exe" "%ROOT%src\interfaces\desktop.py"
pause
