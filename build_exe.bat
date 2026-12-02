@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.tmp" mkdir "%~dp0.tmp"
set "TEMP=%~dp0.tmp"
set "TMP=%~dp0.tmp"
if not exist "%~dp0.venv\Scripts\python.exe" (
    echo Project virtual environment not found. Run install.bat first.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -m pip install --upgrade -r "%~dp0requirements-build.txt"
if errorlevel 1 (
    echo Build dependencies could not be installed.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" "%~dp0build_exe.py" %*
if errorlevel 1 pause
pause
