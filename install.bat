@echo off
setlocal
cd /d "%~dp0"
if not exist "%~dp0.tmp" mkdir "%~dp0.tmp"
set "TEMP=%~dp0.tmp"
set "TMP=%~dp0.tmp"

set "VENV_DIR=%~dp0.venv"
set "VENV_PY=%VENV_DIR%\Scripts\python.exe"
if not defined VIDEO_COLLECTOR_PYTHON set "VIDEO_COLLECTOR_PYTHON=%LocalAppData%\Programs\Python\Python313\python.exe"

if exist "%VENV_PY%" goto install_dependencies
where py >nul 2>&1
if errorlevel 1 goto use_configured_python
py -3.13 --version >nul 2>&1
if errorlevel 1 goto use_configured_python
py -3.13 -m venv "%VENV_DIR%"
if errorlevel 1 goto failed
goto install_dependencies

:use_configured_python
if not exist "%VIDEO_COLLECTOR_PYTHON%" goto missing_python
"%VIDEO_COLLECTOR_PYTHON%" -m venv "%VENV_DIR%"
if errorlevel 1 goto failed

:install_dependencies
"%VENV_PY%" -m pip install --upgrade pip
if errorlevel 1 goto failed
"%VENV_PY%" -m pip install --upgrade -r requirements.txt
if errorlevel 1 goto failed

echo.
echo Virtual environment is ready: %VENV_DIR%
pause
exit /b 0

:missing_python
echo Python 3.13 was not found. Install Python 3.13 or set VIDEO_COLLECTOR_PYTHON to its executable path.
pause
exit /b 1

:failed
echo Environment setup failed. Check the error above and try again.
pause
exit /b 1
