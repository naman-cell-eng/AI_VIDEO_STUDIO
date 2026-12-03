@echo off
setlocal EnableExtensions
pushd "%~dp0" || exit /b 1
set "PYTHONUTF8=1"
set "PATH=%LOCALAPPDATA%\Microsoft\WinGet\Links;%ProgramFiles%\WinGet\Links;%PATH%"

if exist ".venv\Scripts\python.exe" goto python_ready
py -3.12 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python312
py -3.11 -c "import sys; assert sys.maxsize > 2**32" >nul 2>nul
if not errorlevel 1 goto python311
python -c "import sys; assert sys.version_info >= (3, 11) and sys.maxsize > 2**32" >nul 2>nul
if errorlevel 1 goto missing_python
python -m venv .venv
goto check_venv

:python312
py -3.12 -m venv .venv
goto check_venv

:python311
py -3.11 -m venv .venv

:check_venv
if errorlevel 1 goto failed

:python_ready
".venv\Scripts\python.exe" -m pip install -r requirements.txt
if errorlevel 1 goto failed
where ffmpeg >nul 2>nul
if errorlevel 1 goto install_ffmpeg
where ffprobe >nul 2>nul
if not errorlevel 1 goto verify

:install_ffmpeg
where winget >nul 2>nul
if errorlevel 1 goto missing_ffmpeg
winget install --id Gyan.FFmpeg --exact --source winget --accept-package-agreements --accept-source-agreements --disable-interactivity
if errorlevel 1 goto missing_ffmpeg
where ffmpeg >nul 2>nul
if errorlevel 1 goto missing_ffmpeg
where ffprobe >nul 2>nul
if errorlevel 1 goto missing_ffmpeg

:verify
".venv\Scripts\python.exe" -m ai_studio doctor
if errorlevel 1 goto failed
echo.
echo Setup complete. Double-click Start-AI-Studio.cmd to open AI Studio.
popd
pause
exit /b 0

:missing_python
echo Install 64-bit Python 3.11 or 3.12 from python.org, then run this file again.
goto failed

:missing_ffmpeg
echo FFmpeg and FFprobe were not found. Open a new terminal after installing FFmpeg,
echo or add the FFmpeg bin folder to your user PATH and rerun this setup file.

:failed
echo.
echo AI Studio setup could not finish. See docs\TROUBLESHOOTING.md.
popd
pause
exit /b 1
