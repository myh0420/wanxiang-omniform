@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem Keep this file pure ASCII. cmd.exe parses .bat with the console code page
rem (936 on Chinese Windows); UTF-8 Chinese bytes here turn into garbled
rem commands and can eat the trailing line break, so nearby lines get joined
rem and executed. Chinese prompts come from the Python side only.

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
set "PIP_CACHE_DIR=%ROOT%.runtime\cache\pip"
if not exist "%TEMP%" mkdir "%TEMP%" >nul 2>nul

title OmniForm Web
echo.
echo   OmniForm Web
echo   Starting local web app; a busy port moves to the next one,
echo   and the browser opens when it is ready.
echo.

if not exist "%ROOT%.venv\Scripts\python.exe" goto noenv

"%ROOT%.venv\Scripts\python.exe" "%ROOT%scripts\serve.py" --port 8766
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo   [ERROR] Startup failed with code %CODE%. The line above says why.
)
echo.
pause
exit /b %CODE%

:noenv
echo   [ERROR] Python environment not found: %ROOT%.venv
echo   Double-click the dependency installer first.
echo.
pause
exit /b 2
