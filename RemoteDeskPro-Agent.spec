# -*- mode: python ; coding: utf-8 -*-
from PyInstaller.utils.hooks import collect_all

datas = []
binaries = []
hiddenimports = [
    "screen_stream", "host_controls", "workflow_engine", "telemetry",
    "privacy_overlay", "session_recorder", "resumable_transfer",
    "websockets.asyncio.client", "websockets.asyncio.connection",
    "win32gui", "win32process", "win32api", "win32con", "certifi",
    "av", "aiortc", "sounddevice", "webview", "pywinauto",
    "pytesseract", "cv2", "playwright.sync_api", "pyautogui",
    "pyperclip", "psutil",
]
for package in ("aiortc", "av", "sounddevice", "webview", "websockets",
                "pywinauto", "pytesseract", "cv2", "playwright",
                "pyautogui", "pyperclip", "psutil"):
    package_datas, package_binaries, package_hiddenimports = collect_all(package)
    datas += package_datas
    binaries += package_binaries
    hiddenimports += package_hiddenimports

a = Analysis(
    ["agent/host_agent.py"],
    pathex=["agent"],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz, a.scripts, a.binaries, a.datas, [],
    name="RemoteDeskPro-Agent",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
