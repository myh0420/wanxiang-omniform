@echo off
setlocal
chcp 65001 >nul
cd /d "%~dp0"

rem This file must stay pure ASCII: cmd.exe parses .bat with the console code
rem page (936 on Chinese Windows), so UTF-8 Chinese text here gets garbled and
rem can even swallow the following line break. All Chinese text is printed by
rem the Python side instead.

set "ROOT=%~dp0"
set "TEMP=%ROOT%.runtime\temp"
set "TMP=%ROOT%.runtime\temp"
set "TMPDIR=%ROOT%.runtime\temp"
if not exist "%TEMP%" mkdir "%TEMP%" >nul 2>nul

title OmniForm Desktop
echo.
echo   OmniForm Desktop
echo   Starting the desktop window ...
echo.

if not exist "%ROOT%.venv\Scripts\python.exe" goto noenv
"%ROOT%.venv\Scripts\python.exe" "%ROOT%src\interfaces\desktop.py"
set "CODE=%ERRORLEVEL%"
if not "%CODE%"=="0" (
  echo.
  echo   [ERROR] Desktop exited with code %CODE%. See the message above.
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
