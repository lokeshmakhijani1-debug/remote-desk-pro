$ErrorActionPreference = "Stop"
Set-Location (Split-Path $PSScriptRoot -Parent)
$python = Get-Command python -ErrorAction Stop
if (-not (Test-Path "agent/.venv-build")) { & $python.Source -m venv agent/.venv-build }
$venvPython = Join-Path (Get-Location) "agent/.venv-build/Scripts/python.exe"
& $venvPython -m pip install --upgrade pip
& $venvPython -m pip install -r agent/requirements.txt pyinstaller
& $venvPython -m PyInstaller --noconfirm --clean --onefile --windowed --name RemoteDeskPro-Agent --collect-all aiortc --collect-all av --collect-all sounddevice --collect-all webview --collect-all websockets --collect-all mss --collect-all pyautogui --collect-all pyperclip --collect-all imageio_ffmpeg --collect-data imageio_ffmpeg --collect-data certifi --hidden-import screen_stream --hidden-import host_controls --hidden-import workflow_engine --hidden-import telemetry --hidden-import win32gui --hidden-import win32process --hidden-import win32api --hidden-import win32con --hidden-import psutil --hidden-import session_recorder --hidden-import privacy_overlay --hidden-import tkinter --hidden-import certifi --hidden-import websockets.asyncio.client --hidden-import websockets.asyncio.connection --distpath dist --workpath build RemoteDeskPro-Agent.spec
