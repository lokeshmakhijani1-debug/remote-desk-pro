"""Safe host-side OS controls and shortcuts with non-Windows fallbacks."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import Any

_LOCK = threading.RLock()
_LOCK_TIMER: threading.Timer | None = None
_INPUT_LOCKED = False

SHORTCUTS = {
    "copy": ("ctrl", "c"),
    "paste": ("ctrl", "v"),
    "alt_tab": ("alt", "tab"),
    "show_desktop": ("win", "d"),
    "escape": ("esc",),
}


def enumerate_monitors() -> list[dict[str, Any]]:
    """Return mss monitor geometry; index 0 represents the combined desktop."""
    try:
        import mss
        with mss.mss() as capture:
            result = []
            for index, monitor in enumerate(capture.monitors):
                if index == 0:
                    name = "Combined"
                elif index == 1:
                    name = "Primary"
                else:
                    name = f"Secondary {index - 1}"
                result.append({
                    "index": index, "name": name,
                    "left": int(monitor["left"]), "top": int(monitor["top"]),
                    "width": int(monitor["width"]), "height": int(monitor["height"]),
                })
            return result
    except Exception:
        return []


def set_local_input_locked(enabled: bool, timeout_seconds: int = 90) -> bool:
    """Block physical Windows input with an automatic watchdog unlock."""
    global _LOCK_TIMER, _INPUT_LOCKED
    if os.name != "nt":
        return False
    try:
        import ctypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        with _LOCK:
            if _LOCK_TIMER is not None:
                _LOCK_TIMER.cancel()
                _LOCK_TIMER = None
            if not enabled:
                user32.BlockInput(False)
                _INPUT_LOCKED = False
                return True
            timeout = max(15, min(120, int(timeout_seconds)))
            if not user32.BlockInput(True):
                return False
            _INPUT_LOCKED = True
            def watchdog_unlock() -> None:
                global _INPUT_LOCKED, _LOCK_TIMER
                try:
                    ctypes.WinDLL("user32", use_last_error=True).BlockInput(False)
                except Exception:
                    pass
                with _LOCK:
                    _INPUT_LOCKED = False
                    _LOCK_TIMER = None
            _LOCK_TIMER = threading.Timer(timeout, watchdog_unlock)
            _LOCK_TIMER.daemon = True
            _LOCK_TIMER.start()
            return True
    except Exception:
        return False


def local_input_is_locked() -> bool:
    with _LOCK:
        return _INPUT_LOCKED


def perform_power_action(action: str) -> dict[str, Any]:
    """Execute only explicitly supported local Windows power actions."""
    if os.name != "nt":
        return {"success": False, "detail": "Windows host action is unavailable on this platform"}
    try:
        import ctypes
        if action == "lock":
            ok = bool(ctypes.WinDLL("user32", use_last_error=True).LockWorkStation())
        elif action == "sleep":
            ok = bool(ctypes.WinDLL("powrprof", use_last_error=True).SetSuspendState(False, True, False))
        else:
            return {"success": False, "detail": "Unsupported host power action"}
        return {"success": ok, "detail": "Host action accepted" if ok else "Windows rejected the host action"}
    except Exception:
        return {"success": False, "detail": "Windows host action failed safely"}


def perform_shortcut(name: str) -> bool:
    """Dispatch a fixed allowlist of mobile shortcut combinations."""
    keys = SHORTCUTS.get(str(name))
    if not keys:
        return False
    try:
        import pyautogui
        pyautogui.FAILSAFE = False
        pyautogui.hotkey(*keys, _pause=False)
        return True
    except Exception:
        return False


def schedule_agent_restart(delay_seconds: float = 2.5) -> bool:
    """Launch a replacement process after the current agent releases its mutex."""
    if os.name != "nt":
        return False
    def launch() -> None:
        try:
            flags = getattr(subprocess, "DETACHED_PROCESS", 0x00000008) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200)
            subprocess.Popen([sys.executable, *sys.argv], cwd=os.getcwd(), close_fds=True, creationflags=flags)
        except Exception:
            pass
    timer = threading.Timer(max(1.5, min(10.0, float(delay_seconds))), launch)
    timer.daemon = False
    timer.start()
    return True
