@echo off
setlocal EnableExtensions
title Remote Desk Pro V2 - Local Test

cd /d "%~dp0.."
set "RDP_ROOT=%CD%"
set "RDP_SERVER=http://127.0.0.1:8000"
set "PYTHON_EXE="
set "PYTHON_ARGS="

echo.
echo ============================================================
echo   Remote Desk Pro V2 - Windows 10 local test launcher
echo ============================================================
echo.

if not exist "backend\main.py" (
  echo [ERROR] Run this script from the repository's scripts folder.
  pause
  exit /b 1
)

echo [1/4] Checking TCP port 8000...
set "PORT_PID="
for /f "tokens=5" %%P in ('netstat -ano -p tcp ^| findstr /R /C:":8000 .*LISTENING"') do set "PORT_PID=%%P"
if defined PORT_PID (
  echo       Port 8000 is occupied by PID %PORT_PID%. Stopping that listener...
  taskkill /PID %PORT_PID% /T /F >nul 2>&1
  timeout /t 2 /nobreak >nul
  set "PORT_PID="
  for /f "tokens=5" %%P in ('netstat -ano -p tcp ^| findstr /R /C:":8000 .*LISTENING"') do set "PORT_PID=%%P"
  if defined PORT_PID (
    echo [ERROR] Could not free port 8000. PID %PORT_PID% is still listening.
    pause
    exit /b 1
  )
)
echo       Port 8000 is available.

echo [2/4] Selecting and activating Python environment...
if exist ".venv\Scripts\python.exe" (
  set "PYTHON_EXE=%RDP_ROOT%\.venv\Scripts\python.exe"
  if exist ".venv\Scripts\activate.bat" call ".venv\Scripts\activate.bat"
) else if exist "venv\Scripts\python.exe" (
  set "PYTHON_EXE=%RDP_ROOT%\venv\Scripts\python.exe"
  if exist "venv\Scripts\activate.bat" call "venv\Scripts\activate.bat"
) else (
  for /f "delims=" %%P in ('where py 2^>nul') do if not defined PYTHON_EXE set "PYTHON_EXE=%%P"
  set "PYTHON_ARGS=-3.12"
)
if not defined PYTHON_EXE (
  echo [ERROR] Python 3.12 or a local .venv/venv was not found.
  pause
  exit /b 1
)
echo       Python: %PYTHON_EXE% %PYTHON_ARGS%

echo [3/4] Starting the local FastAPI relay...
start "Remote Desk Pro V2 Backend" /D "%RDP_ROOT%" cmd /k ""%PYTHON_EXE%" %PYTHON_ARGS% -m uvicorn backend.main:app --host 127.0.0.1 --port 8000"
powershell -NoProfile -ExecutionPolicy Bypass -Command "$until=(Get-Date).AddSeconds(40); do { if (Test-NetConnection 127.0.0.1 -Port 8000 -InformationLevel Quiet) { exit 0 }; Start-Sleep -Seconds 1 } while ((Get-Date) -lt $until); exit 1"
if errorlevel 1 (
  echo [ERROR] Backend did not start on 127.0.0.1:8000. Check its console for missing dependencies.
  pause
  exit /b 1
)
echo       Backend is listening at %RDP_SERVER%.

echo [4/4] Launching the V2 Windows Agent...
if exist "dist\RemoteDeskPro-Agent.exe" (
  start "Remote Desk Pro V2 Agent" "%RDP_ROOT%\dist\RemoteDeskPro-Agent.exe"
) else if exist "RemoteDeskPro-Agent.exe" (
  start "Remote Desk Pro V2 Agent" "%RDP_ROOT%\RemoteDeskPro-Agent.exe"
) else (
  echo       Packaged EXE not found; launching the source agent with Python.
  start "Remote Desk Pro V2 Agent" /D "%RDP_ROOT%" cmd /k ""%PYTHON_EXE%" %PYTHON_ARGS% agent\host_agent.py"
)

echo.
echo [OK] Backend and V2 Agent launch requests completed.
echo      Backend: %RDP_SERVER%
echo      Backend logs: see the Remote Desk Pro V2 Backend window.
echo      Stop the backend and agent from their respective windows.
echo.
pause
endlocal
