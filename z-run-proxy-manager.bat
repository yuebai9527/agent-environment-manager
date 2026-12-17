@echo off
setlocal DisableDelayedExpansion
cd /d "%~dp0"
set "PROXY_DESK_PYTHON_EXE="
where /q python.exe
if not errorlevel 1 (
    for /f "delims=" %%P in ('python.exe -c "import sys; print(sys.executable) if sys.version_info[:2] >= (3, 11) else None" 2^>NUL') do if exist "%%P" set "PROXY_DESK_PYTHON_EXE=%%P"
)
if not defined PROXY_DESK_PYTHON_EXE (
    for /f "delims=" %%P in ('py.exe -3 -c "import sys; print(sys.executable) if sys.version_info[:2] >= (3, 11) else None" 2^>NUL') do if exist "%%P" set "PROXY_DESK_PYTHON_EXE=%%P"
)
if not defined PROXY_DESK_PYTHON_EXE (
    echo Python 3.11 or newer was not found.
    pause
    exit /b 1
)
for %%P in ("%PROXY_DESK_PYTHON_EXE%") do set "PROXY_DESK_PYTHONW_EXE=%%~dpPpythonw.exe"
if not exist "%PROXY_DESK_PYTHONW_EXE%" (
    echo pythonw.exe was not found beside Python.
    pause
    exit /b 1
)
start "" "%PROXY_DESK_PYTHONW_EXE%" "%~dp0workbench_launcher.py" %*
if errorlevel 1 pause
