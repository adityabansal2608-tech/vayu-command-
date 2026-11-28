@echo off
setlocal EnableExtensions
title VayuCommand NCR
cd /d "%~dp0"

set "PORT=8000"
set "RELOAD="
if /i "%~1"=="dev" set "RELOAD=--reload"

echo ============================================
echo   VayuCommand NCR  -  demo mode (synthetic)
echo ============================================

rem ---- 1. already running? just open the browser
netstat -ano | findstr /R /C:":%PORT% .*LISTENING" >nul 2>&1
if not errorlevel 1 (
  echo Port %PORT% is already in use - assuming VayuCommand is running. Opening browser...
  start "" "http://localhost:%PORT%"
  timeout /t 3 >nul
  exit /b 0
)

rem ---- 2. find Python 3.10+
set "PY="
py -3 -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1 && set "PY=py -3"
if not defined PY python -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1 && set "PY=python"
if not defined PY (
  echo [ERROR] Python 3.10 or newer was not found. Install it from https://www.python.org/downloads/
  echo         and tick "Add python.exe to PATH" during setup.
  pause
  exit /b 1
)

rem ---- 3. virtual environment + dependencies (first run only, needs internet)
if not exist ".venv\Scripts\python.exe" (
  echo Creating virtual environment...
  %PY% -m venv .venv
  if errorlevel 1 ( echo [ERROR] Could not create .venv & pause & exit /b 1 )
)
if not exist ".venv\.deps_installed" (
  echo Installing dependencies - this takes a few minutes the first time...
  ".venv\Scripts\python.exe" -m pip install --upgrade pip >nul 2>&1
  ".venv\Scripts\python.exe" -m pip install -r backend\requirements.txt
  if errorlevel 1 ( echo [ERROR] pip install failed - check your internet connection. & pause & exit /b 1 )
  echo ok> ".venv\.deps_installed"
)

rem ---- 4. settings file (optional edits: demo password, API keys)
if not exist ".env" copy /y ".env.example" ".env" >nul

rem ---- 5. open the browser as soon as the server answers (model training takes ~20-40 s)
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 180;$i++){try{Invoke-WebRequest 'http://127.0.0.1:%PORT%/api/meta' -UseBasicParsing -TimeoutSec 2 | Out-Null; Start-Process 'http://localhost:%PORT%'; break}catch{Start-Sleep 1}}"

echo.
echo Starting server on http://localhost:%PORT%  (API docs: /docs)
echo Login: pick a demo account, password vayu@demo  (use admin or officer_priya for the Demo Scenario page)
echo First start trains the forecast models - please wait. Press Ctrl+C to stop.
echo.

pushd backend
"..\.venv\Scripts\python.exe" -m uvicorn app.api:app --host 127.0.0.1 --port %PORT% %RELOAD%
popd

echo.
echo Server stopped.
pause
