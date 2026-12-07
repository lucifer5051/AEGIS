@echo off
setlocal
title SAGE Desktop
cd /d "%~dp0"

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

powershell -NoProfile -Command "try { $r = Invoke-WebRequest -UseBasicParsing -Uri 'http://127.0.0.1:11434/api/tags' -TimeoutSec 2; exit 0 } catch { exit 1 }"
if errorlevel 1 (
    set /p START_OLLAMA=Ollama is not answering on 127.0.0.1:11434. Start 'ollama serve' in background? [y/N]: 
    if /I "%START_OLLAMA%"=="y" (
        start "" /B ollama serve
        timeout /t 3 /nobreak >nul
    )
)

"%PY_EXE%" -m src.cli doctor --quick
if errorlevel 1 (
    echo [ERROR] SAGE doctor --quick failed. Fix the failing check above before launching.
    pause
    exit /b 1
)

start "" "%PY_EXE%" "%~dp0sage_desktop.py"
exit /b 0
