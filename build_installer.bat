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
"%~dp0.venv\Scripts\python.exe" -m pip install -r "%~dp0requirements-build.txt"
if errorlevel 1 (
    echo Build dependencies could not be installed.
    pause
    exit /b 1
)
"%~dp0.venv\Scripts\python.exe" -X utf8 "%~dp0build_installer.py" %*
set "INSTALLER_BUILD_EXIT=%ERRORLEVEL%"
pause
exit /b %INSTALLER_BUILD_EXIT%
