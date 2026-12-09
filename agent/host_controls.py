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


# Privacy mode uses low-level hooks rather than BlockInput. This distinction is
# important: Windows only permits the thread that called BlockInput(TRUE) to
# inject SendInput events while that global block is active. Low-level hooks can
# suppress physical input while passing through injected PyAutoGUI/SendInput
# events generated by the remote-control dispatcher.
_PRIVACY_LOCK = threading.RLock()
_PRIVACY_LOCK_RELEASE = None
_PRIVACY_LOCK_THREAD = None
_PRIVACY_LOCKED = False


def set_privacy_input_locked(enabled: bool, on_emergency_unlock=None) -> bool:
    """Suppress physical input but allow injected remote control; Ctrl+Alt+Shift+U unlocks."""
    global _PRIVACY_LOCK_RELEASE, _PRIVACY_LOCK_THREAD, _PRIVACY_LOCKED
    if os.name != "nt":
        return False

    if not enabled:
        with _PRIVACY_LOCK:
            release, worker = _PRIVACY_LOCK_RELEASE, _PRIVACY_LOCK_THREAD
        if release is None:
            return True
        release.set()
        try:
            import ctypes
            if worker is not None and worker.ident:
                ctypes.windll.user32.PostThreadMessageW(worker.ident, 0x0012, 0, 0)
        except Exception:
            pass
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=4)
        return worker is None or not worker.is_alive()

    with _PRIVACY_LOCK:
        if _PRIVACY_LOCKED and _PRIVACY_LOCK_THREAD is not None and _PRIVACY_LOCK_THREAD.is_alive():
            return True
        ready = threading.Event()
        release = threading.Event()
        result = {"installed": False, "error": None}

        def hook_worker():
            global _PRIVACY_LOCK_RELEASE, _PRIVACY_LOCK_THREAD, _PRIVACY_LOCKED
            import ctypes
            from ctypes import wintypes

            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            thread_id = int(kernel32.GetCurrentThreadId())
            keyboard_hook = None
            mouse_hook = None
            pressed = set()
            callback_fired = threading.Event()

            class KBDLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("vkCode", wintypes.DWORD), ("scanCode", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            class MSLLHOOKSTRUCT(ctypes.Structure):
                _fields_ = [
                    ("pt", wintypes.POINT), ("mouseData", wintypes.DWORD),
                    ("flags", wintypes.DWORD), ("time", wintypes.DWORD),
                    ("dwExtraInfo", ctypes.c_size_t),
                ]

            hook_proc_type = ctypes.WINFUNCTYPE(
                ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            )
            user32.SetWindowsHookExW.argtypes = [
                ctypes.c_int, hook_proc_type, ctypes.c_void_p, wintypes.DWORD
            ]
            user32.SetWindowsHookExW.restype = ctypes.c_void_p
            user32.CallNextHookEx.argtypes = [
                ctypes.c_void_p, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM
            ]
            user32.CallNextHookEx.restype = ctypes.c_ssize_t
            user32.UnhookWindowsHookEx.argtypes = [ctypes.c_void_p]
            user32.UnhookWindowsHookEx.restype = wintypes.BOOL
            user32.GetMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT
            ]
            user32.GetMessageW.restype = ctypes.c_int
            user32.PeekMessageW.argtypes = [
                ctypes.POINTER(wintypes.MSG), wintypes.HWND, wintypes.UINT, wintypes.UINT, wintypes.UINT
            ]
            kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
            kernel32.GetModuleHandleW.restype = ctypes.c_void_p
            call_next = user32.CallNextHookEx

            def next_hook(hook, code, message, data):
                return call_next(hook, code, message, data)

            def keyboard_proc(code, message, data):
                if code < 0:
                    return next_hook(keyboard_hook, code, message, data)
                item = ctypes.cast(data, ctypes.POINTER(KBDLLHOOKSTRUCT)).contents
                vk = int(item.vkCode)
                if item.flags & 0x10:  # LLKHF_INJECTED: remote SendInput must pass.
                    return next_hook(keyboard_hook, code, message, data)
                is_down = message in (0x0100, 0x0104)
                is_up = message in (0x0101, 0x0105)
                if is_down:
                    pressed.add(vk)
                    control_down = bool(pressed.intersection({0x11, 0xA2, 0xA3}))
                    alt_down = bool(pressed.intersection({0x12, 0xA4, 0xA5}))
                    shift_down = bool(pressed.intersection({0x10, 0xA0, 0xA1}))
                    if vk == 0x55 and control_down and alt_down and shift_down:
                        if not callback_fired.is_set():
                            callback_fired.set()
                            release.set()
                            user32.PostThreadMessageW(thread_id, 0x0012, 0, 0)
                            if callable(on_emergency_unlock):
                                threading.Thread(
                                    target=on_emergency_unlock,
                                    name="RDPPrivacyEmergencyUnlock",
                                    daemon=True,
                                ).start()
                        return 1
                elif is_up:
                    pressed.discard(vk)
                # Swallow every non-injected physical key while privacy mode is on.
                return 1

            def mouse_proc(code, message, data):
                if code < 0:
                    return next_hook(mouse_hook, code, message, data)
                item = ctypes.cast(data, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
                if item.flags & 0x01:  # LLMHF_INJECTED: remote mouse events pass.
                    return next_hook(mouse_hook, code, message, data)
                return 1

            keyboard_callback = hook_proc_type(keyboard_proc)
            mouse_callback = hook_proc_type(mouse_proc)
            try:
                msg = wintypes.MSG()
                user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
                module = kernel32.GetModuleHandleW(None)
                keyboard_hook = user32.SetWindowsHookExW(13, keyboard_callback, module, 0)
                mouse_hook = user32.SetWindowsHookExW(14, mouse_callback, module, 0)
                if not keyboard_hook or not mouse_hook:
                    result["error"] = ctypes.get_last_error()
                    raise OSError(result["error"], "Could not install privacy input hooks")
                result["installed"] = True
                ready.set()
                while not release.is_set():
                    code = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                    if code <= 0:
                        break
            except Exception as exc:
                result["error"] = str(exc)
            finally:
                ready.set()
                if keyboard_hook:
                    user32.UnhookWindowsHookEx(keyboard_hook)
                if mouse_hook:
                    user32.UnhookWindowsHookEx(mouse_hook)
                with _PRIVACY_LOCK:
                    if _PRIVACY_LOCK_RELEASE is release:
                        _PRIVACY_LOCKED = False
                        _PRIVACY_LOCK_RELEASE = None
                        _PRIVACY_LOCK_THREAD = None

        worker = threading.Thread(target=hook_worker, name="RDPPrivacyInputFilter", daemon=True)
        _PRIVACY_LOCK_RELEASE = release
        _PRIVACY_LOCK_THREAD = worker
        worker.start()

    if not ready.wait(timeout=4):
        release.set()
        return False
    if not result["installed"]:
        release.set()
        worker.join(timeout=1)
        return False
    with _PRIVACY_LOCK:
        if _PRIVACY_LOCK_RELEASE is release:
            _PRIVACY_LOCKED = True
    return True


def privacy_input_is_locked() -> bool:
    with _PRIVACY_LOCK:
        return _PRIVACY_LOCKED
