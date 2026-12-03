@echo off
setlocal EnableExtensions
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%ProgramFiles%\WinGet\Links;%PATH%"
if not exist ".venv\Scripts\pythonw.exe" goto setup
".venv\Scripts\python.exe" -c "import cv2, numpy, PIL; from PySide6 import QtMultimedia" >nul 2>nul
if errorlevel 1 goto setup
start "" ".venv\Scripts\pythonw.exe" -m ai_studio desktop
popd
exit /b 0

:setup
echo Run Setup-Windows.cmd first, then open this launcher again.
popd
pause
exit /b 1
