@echo off
setlocal
title SAGE
cd /d "%~dp0"

REM Launch_SAGE.bat            -> SAGE web UI (FastAPI backend + React frontend) in the default browser
REM Launch_SAGE.bat desktop    -> classic PySide6 desktop window (the web UI is the primary interface)
REM Launch_SAGE.bat --stop     -> stop a running SAGE web instance

set "PY_EXE="
if exist "%USERPROFILE%\.aegis\venv\Scripts\python.exe" (
    set "PY_EXE=%USERPROFILE%\.aegis\venv\Scripts\python.exe"
) else if exist "%~dp0.venv\Scripts\python.exe" (
    set "PY_EXE=%~dp0.venv\Scripts\python.exe"
) else (
    echo [ERROR] Python virtualenv not found in %%USERPROFILE%%\.aegis\venv or %~dp0.venv
    pause
    exit /b 1
)

if /I "%~1"=="desktop" (
    echo Starting the SAGE desktop window...
    start "" "%PY_EXE%" "%~dp0sage_desktop.py"
    exit /b 0
)

if not exist "%~dp0web\dist\index.html" (
    echo [SETUP] The web UI is not built yet; building web\dist now ^(one time^)...
    where npm >nul 2>nul
    if errorlevel 1 (
        echo [ERROR] Node.js ^(npm^) is required to build the web UI. Install Node.js 20+ and run this again,
        echo         or build manually from the web folder: npm install ^&^& npm run build
        pause
        exit /b 1
    )
    pushd "%~dp0web"
    if not exist "node_modules" (
        call npm install
        if errorlevel 1 (
            popd
            echo [ERROR] npm install failed. Fix the error above, then run "npm install ^&^& npm run build" in web\.
            pause
            exit /b 1
        )
    )
    call npm run build
    if errorlevel 1 (
        popd
        echo [ERROR] Building the web UI failed. Fix the error above, then run "npm run build" in web\.
        pause
        exit /b 1
    )
    popd
)

"%PY_EXE%" -m src.cli doctor --quick
if errorlevel 1 (
    echo [ERROR] SAGE doctor --quick failed. Fix the failing check above before launching.
    pause
    exit /b 1
)

echo Starting the SAGE web UI. Your default browser opens once the local API is healthy.
echo Keep this window open; press Ctrl+C to stop SAGE.
"%PY_EXE%" -m src.launcher %*
if errorlevel 1 (
    echo [ERROR] SAGE stopped with an error. Logs: %%LOCALAPPDATA%%\SAGE\logs
    pause
)
exit /b 0
