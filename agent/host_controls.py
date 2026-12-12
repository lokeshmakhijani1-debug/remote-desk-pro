"""Safe host-side OS controls and shortcuts with non-Windows fallbacks."""
from __future__ import annotations

import os
import subprocess
import sys
import threading
from typing import Any

_LOCK = threading.RLock()
_LOCK_RELEASE: threading.Event | None = None
_LOCK_THREAD: threading.Thread | None = None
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
    """Block physical Windows input on a dedicated thread with a same-thread watchdog unlock."""
    global _LOCK_RELEASE, _LOCK_THREAD, _INPUT_LOCKED
    if os.name != "nt":
        return False

    if not enabled:
        with _LOCK:
            release, worker = _LOCK_RELEASE, _LOCK_THREAD
        if release is None:
            return True
        release.set()
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=4)
        return worker is None or not worker.is_alive()

    timeout = max(15, min(120, int(timeout_seconds)))
    ready = threading.Event()
    release = threading.Event()
    result = {"blocked": False}

    with _LOCK:
        if _INPUT_LOCKED and _LOCK_RELEASE is not None:
            return True

        def hold_blocked_input() -> None:
            global _LOCK_RELEASE, _LOCK_THREAD, _INPUT_LOCKED
            import ctypes
            user32 = None
            try:
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                result["blocked"] = bool(user32.BlockInput(True))
            except Exception:
                result["blocked"] = False
            finally:
                ready.set()
            try:
                if result["blocked"]:
                    # BlockInput(FALSE) must be called by the same thread that
                    # successfully called BlockInput(TRUE); do not use Timer.
                    release.wait(timeout)
            finally:
                if result["blocked"] and user32 is not None:
                    try:
                        user32.BlockInput(False)
                    except Exception:
                        pass
                with _LOCK:
                    if _LOCK_RELEASE is release:
                        _INPUT_LOCKED = False
                        _LOCK_RELEASE = None
                        _LOCK_THREAD = None

        worker = threading.Thread(target=hold_blocked_input, name="RDPHostInputWatchdog", daemon=True)
        _LOCK_RELEASE = release
        _LOCK_THREAD = worker
        worker.start()

    if not ready.wait(timeout=3):
        release.set()
        return False
    if not result["blocked"]:
        release.set()
        worker.join(timeout=1)
        return False
    with _LOCK:
        if _LOCK_RELEASE is release:
            _INPUT_LOCKED = True
    return True

def local_input_is_locked() -> bool:
    with _LOCK:
        return _INPUT_LOCKED


def perform_power_action(action: str, *, authorized: bool = False) -> dict[str, Any]:
    """Execute an explicitly authorized local Windows power action."""
    if not authorized:
        return {"success": False, "detail": "Host power action requires explicit host-agent authorization"}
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
    if os.name != "nt":
        return False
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
