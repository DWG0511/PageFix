@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

echo ============================================
echo   PageFix - Document Scanning Workstation
echo ============================================
echo.

where python >nul 2>nul
if errorlevel 1 (
  echo [ERROR] Python not found. Install Python 3.10+ and add it to PATH.
  echo         https://www.python.org/downloads/
  pause
  exit /b 1
)

if not exist ".venv\Scripts\python.exe" (
  echo [1/2] Creating virtual environment...
  python -m venv .venv
  if errorlevel 1 goto fail
  echo [2/2] Installing dependencies, this may take a few minutes...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip -q
  ".venv\Scripts\python.exe" -m pip install -r requirements.txt
  if errorlevel 1 goto fail
)

echo.
echo Starting service...
".venv\Scripts\python.exe" run.py
goto end

:fail
echo.
echo [ERROR] Setup failed. Check your network or Python installation.
pause
exit /b 1

:end
endlocal
