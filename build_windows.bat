@echo off
rem Build dist\SAGE\SAGE.exe — a complete onedir distribution.
rem   1. build the React frontend into web\dist
rem   2. freeze the launcher + backend with PyInstaller
rem Output: dist\SAGE\SAGE.exe (double-click to start SAGE)
setlocal enabledelayedexpansion
cd /d "%~dp0"

if "%PYTHON%"=="" set "PYTHON=python"

echo [1/4] Checking tools
"%PYTHON%" -c "import sys; print('Python', sys.version.split()[0])" || goto :fail
where node >nul 2>nul || (echo Node.js is required to build the frontend. & goto :fail)
"%PYTHON%" -c "import PyInstaller" 2>nul || (
  echo Installing PyInstaller into the current Python environment...
  "%PYTHON%" -m pip install --disable-pip-version-check pyinstaller || goto :fail
)

echo [2/4] Building the frontend
pushd web
if exist package-lock.json (
  call npm ci || goto :fail_pop
) else (
  call npm install || goto :fail_pop
)
call npm run build || goto :fail_pop
popd
if not exist "web\dist\index.html" (echo Frontend build produced no web\dist\index.html & goto :fail)

echo [3/4] Freezing SAGE with PyInstaller
"%PYTHON%" -m PyInstaller --noconfirm --clean SAGE.spec || goto :fail

echo [4/4] Copying documentation and model notes
if not exist "dist\SAGE\README.md" copy /y README.md "dist\SAGE\README.md" >nul
if not exist "dist\SAGE\docs" mkdir "dist\SAGE\docs"
copy /y docs\WEB_UI.md "dist\SAGE\docs\WEB_UI.md" >nul 2>nul

echo.
echo Build complete: dist\SAGE\SAGE.exe
echo Double-click it to start SAGE; the browser opens when the API is healthy.
echo Logs: %%LOCALAPPDATA%%\SAGE\logs
goto :eof

:fail_pop
popd
:fail
echo.
echo BUILD FAILED — see the messages above.
exit /b 1
