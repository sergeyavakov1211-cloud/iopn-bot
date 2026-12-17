@echo off
REM ------------------------------------------------------------------
REM IOPN Bot — one-click launcher for Windows.
REM   * creates .venv on first run
REM   * installs dependencies
REM   * launches the GUI
REM ------------------------------------------------------------------
setlocal EnableDelayedExpansion
cd /d "%~dp0"

REM --- locate Python 3.10+ -------------------------------------------
set "PY="
for %%P in (py.exe python3.exe python.exe) do (
    where %%P >nul 2>nul && set "PY=%%P" && goto :found
)
:found
if "%PY%"=="" (
    echo [ERROR] Python not found in PATH.
    echo Install Python 3.10 or newer from https://www.python.org/downloads/windows/
    echo Make sure "Add Python to PATH" is checked during install, then rerun this script.
    pause
    exit /b 1
)

REM --- create venv on first run --------------------------------------
if not exist ".venv\Scripts\python.exe" (
    echo [setup] Creating virtual environment in .venv ...
    if /I "%PY%"=="py.exe" (
        py -3 -m venv .venv
    ) else (
        "%PY%" -m venv .venv
    )
    if errorlevel 1 (
        echo [ERROR] Failed to create virtual environment.
        pause
        exit /b 1
    )
)

REM --- install deps once (sentinel = .venv\.deps-installed) ---------
set "STAMP=.venv\.deps-installed"
set "NEED_INSTALL=0"
if not exist "%STAMP%" set "NEED_INSTALL=1"
REM re-install if requirements.txt was changed after the stamp
if exist "%STAMP%" (
    for %%F in (requirements.txt) do set "REQ_TIME=%%~tF"
    for %%F in ("%STAMP%") do set "STAMP_TIME=%%~tF"
    if "!REQ_TIME!" gtr "!STAMP_TIME!" set "NEED_INSTALL=1"
)
if "%NEED_INSTALL%"=="1" (
    echo [setup] Installing dependencies ...
    ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul
    ".venv\Scripts\python.exe" -m pip install -r requirements.txt
    if errorlevel 1 (
        echo [ERROR] pip install failed. See output above.
        pause
        exit /b 1
    )
    echo ok > "%STAMP%"
)

REM --- launch GUI ----------------------------------------------------
echo [run] Starting IOPN Bot ...
".venv\Scripts\python.exe" app.py
set "RC=%ERRORLEVEL%"
if not "%RC%"=="0" (
    echo.
    echo [WARN] App exited with code %RC%.
    pause
)
endlocal
