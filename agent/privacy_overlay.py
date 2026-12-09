"""Persistent multi-monitor privacy curtain for Windows hosts."""
from __future__ import annotations

import ctypes
import logging
import os
import threading
import tkinter as tk
from ctypes import wintypes
from typing import Callable, Optional

log = logging.getLogger("remote-desk-agent.privacy")

WDA_EXCLUDEFROMCAPTURE = 0x00000011
SS_BLACKRECT = 0x00000004
GWL_EXSTYLE = -20
WS_EX_NOACTIVATE = 0x08000000
WS_EX_LAYERED = 0x00080000
HWND_TOPMOST = -1
SWP_NOACTIVATE = 0x0010
SWP_SHOWWINDOW = 0x0040
SWP_FRAMECHANGED = 0x0020
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
EMERGENCY_HOTKEY_ID = 0x5244
EMERGENCY_HOTKEY_MODIFIERS = 0x0002 | 0x0001 | 0x0004
EMERGENCY_HOTKEY_KEY = ord("U")


def _monitor_rectangles() -> list[tuple[int, int, int, int]]:
    """Return each physical monitor rectangle, not the combined virtual desktop."""
    try:
        import mss
        with mss.mss() as capture:
            rectangles = []
            for monitor in capture.monitors[1:]:
                left, top = int(monitor["left"]), int(monitor["top"])
                width, height = int(monitor["width"]), int(monitor["height"])
                if width > 0 and height > 0:
                    rectangles.append((left, top, width, height))
            if rectangles:
                return rectangles
    except Exception:
        log.warning("Could not enumerate physical monitors; falling back to the primary display", exc_info=True)
    user32 = ctypes.windll.user32
    return [(0, 0, int(user32.GetSystemMetrics(0)), int(user32.GetSystemMetrics(1)))]


class PrivacyBanner:
    """Manage a solid-black topmost window on every monitor and an emergency unlock."""

    def __init__(
        self,
        on_emergency_unlock: Optional[Callable[[], None]] = None,
        on_unlock: Optional[Callable[[], None]] = None,
        **kwargs,
    ):
        self._on_unlock = on_emergency_unlock or on_unlock
        self._active = False
        self._mode = "black"
        self._root = None
        self._windows: list[tk.Misc] = []
        self._hwnds: list[int] = []
        self._thread = None
        self._ready = threading.Event()
        self._stop_flag = threading.Event()
        self._stopped = self._stop_flag
        self._lock = threading.RLock()
        self._hotkey_thread = None
        self._hotkey_thread_id = None
        self._affinity_failures: list[int] = []

    def start(self, mode: str = "black", **kwargs) -> bool:
        if os.name != "nt":
            return False
        with self._lock:
            if self._active and self._thread and self._thread.is_alive():
                self._mode = mode if mode in ("black", "banner") else "black"
                return True
            self._mode = mode if mode in ("black", "banner") else "black"
            self._active = True
            self._ready.clear()
            self._stop_flag.clear()
            self._thread = threading.Thread(target=self._run_tk, name="RDPPrivacyCurtain", daemon=True)
            self._thread.start()
            self._hotkey_thread = threading.Thread(
                target=self._run_hotkey_listener, name="privacy-emergency-hotkey", daemon=True
            )
            self._hotkey_thread.start()
        if not self._ready.wait(timeout=4.0):
            log.error("Privacy curtain startup timed out")
            self.stop()
            return False
        with self._lock:
            return bool(self._active and self._hwnds)

    def enable(self, mode: str = "black", **kwargs) -> bool:
        return self.start(mode=mode, **kwargs)

    def show(self, mode: str = "black", **kwargs) -> bool:
        return self.start(mode=mode, **kwargs)

    def _signal_hotkey_stop(self) -> None:
        thread_id = self._hotkey_thread_id
        if thread_id is None or os.name != "nt":
            return
        try:
            ctypes.windll.user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        except Exception:
            log.debug("Could not stop privacy hotkey listener", exc_info=True)

    def stop(self) -> bool:
        with self._lock:
            was_active = self._active
            self._active = False
            self._stop_flag.set()
            root = self._root
            worker = self._thread
            self._root = None
        self._signal_hotkey_stop()
        if root is not None:
            try:
                root.after(0, root.destroy)
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    log.debug("Privacy curtain window destroy failed", exc_info=True)
        if worker is not None and worker is not threading.current_thread():
            worker.join(timeout=3.0)
        return was_active

    def disable(self) -> bool:
        return self.stop()

    def hide(self) -> bool:
        return self.stop()

    def close(self) -> bool:
        return self.stop()

    def is_enabled(self) -> bool:
        return self._active

    @property
    def active(self) -> bool:
        return self._active

    @property
    def hwnd(self) -> int:
        return self._hwnds[0] if self._hwnds else 0

    @property
    def hwnds(self) -> tuple[int, ...]:
        return tuple(self._hwnds)

    @property
    def affinity_failures(self) -> tuple[int, ...]:
        return tuple(self._affinity_failures)

    def _trigger_unlock(self, _event=None):
        self.stop()
        if self._on_unlock:
            try:
                self._on_unlock()
            except Exception:
                log.exception("Emergency privacy unlock callback failed")
        return "break"

    def _run_hotkey_listener(self) -> None:
        if os.name != "nt":
            return
        user32 = None
        registered = False
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._hotkey_thread_id = int(kernel32.GetCurrentThreadId())
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            if self._stop_flag.is_set():
                return
            registered = bool(user32.RegisterHotKey(None, 0x5244, 0x0002 | 0x0001 | 0x0004, ord("U")))
            if not registered:
                log.warning("Privacy emergency hotkey Ctrl+Alt+Shift+U could not be registered")
                return
            log.info("Privacy emergency unlock shortcut registered: Ctrl+Alt+Shift+U")
            while not self._stop_flag.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                if msg.message == 0x0312 and msg.wParam == 0x5244:
                    log.warning("Privacy curtain emergency unlock shortcut pressed")
                    self._trigger_unlock()
                    break
        except Exception:
            log.exception("Privacy emergency hotkey listener failed")
        finally:
            if registered and user32 is not None:
                try:
                    user32.UnregisterHotKey(None, 0x5244)
                except Exception:
                    log.debug("Privacy hotkey unregister failed", exc_info=True)
            self._hotkey_thread_id = None

    @staticmethod
    def _user32():
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
        user32.GetAncestor.restype = wintypes.HWND
        user32.GetParent.argtypes = [wintypes.HWND]
        user32.GetParent.restype = wintypes.HWND
        user32.GetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetLayeredWindowAttributes.argtypes = [
            wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD
        ]
        user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
        user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
        user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
        user32.SetWindowPos.argtypes = [
            wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
            ctypes.c_int, ctypes.c_int, wintypes.UINT,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        return user32

    @staticmethod
    def _handle_value(hwnd) -> int:
        """Normalize Win32 handles returned as either ints or ctypes wrappers."""
        return int(getattr(hwnd, "value", hwnd) or 0)

    @staticmethod
    def _top_level_hwnd(window) -> int:
        user32 = PrivacyBanner._user32()
        child = wintypes.HWND(int(window.winfo_id()))
        hwnd = user32.GetAncestor(child, 2)
        if not PrivacyBanner._handle_value(hwnd):
            hwnd = user32.GetParent(child)
        if not PrivacyBanner._handle_value(hwnd):
            hwnd = child
        return PrivacyBanner._handle_value(hwnd)

    def _configure_window(self, window, rectangle: tuple[int, int, int, int]) -> int:
        left, top, width, height = rectangle
        window.overrideredirect(True)
        window.attributes("-topmost", True)
        window.configure(bg="#000000")
        window.geometry(f"{width}x{height}{left:+d}{top:+d}")
        window.update_idletasks()
        window.deiconify()
        window.lift()
        hwnd = wintypes.HWND(self._top_level_hwnd(window))
        user32 = self._user32()
        try:
            ex_style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex_style | WS_EX_NOACTIVATE | WS_EX_LAYERED)
            user32.SetLayeredWindowAttributes(hwnd, 0, 255, 0x0002)
            user32.SetWindowPos(
                hwnd, wintypes.HWND(HWND_TOPMOST), left, top, width, height,
                SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_FRAMECHANGED,
            )
            affinity_ok = bool(user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE))
            if not affinity_ok:
                self._affinity_failures.append(self._handle_value(hwnd))
                error = ctypes.get_last_error()
                log.error("SetWindowDisplayAffinity(WDA_EXCLUDEFROMCAPTURE) failed hwnd=%s winerror=%s", hwnd, error)
            else:
                log.info("Privacy curtain capture exclusion applied hwnd=%s", hwnd)
        except Exception:
            self._affinity_failures.append(self._handle_value(hwnd))
            log.exception("Could not fully configure privacy curtain hwnd=%s", hwnd)
        return hwnd

    def _enforce_topmost(self) -> None:
        if self._stop_flag.is_set():
            return
        user32 = self._user32()
        for hwnd in tuple(self._hwnds):
            try:
                user32.SetWindowPos(
                    wintypes.HWND(hwnd), wintypes.HWND(HWND_TOPMOST), 0, 0, 0, 0,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_NOMOVE | SWP_NOSIZE,
                )
            except Exception:
                log.debug("Could not reassert privacy topmost state hwnd=%s", hwnd, exc_info=True)
        root = self._root
        if root is not None:
            root.after(750, self._enforce_topmost)

    def _run_tk(self) -> None:
        root = None
        try:
            root = tk.Tk()
            self._root = root
            root.withdraw()
            rectangles = _monitor_rectangles()
            windows: list[tk.Misc] = []
            for index, rectangle in enumerate(rectangles):
                window = root if index == 0 else tk.Toplevel(root)
                self._configure_window(window, rectangle)
                windows.append(window)
            with self._lock:
                self._windows = windows
                self._hwnds = [self._top_level_hwnd(window) for window in windows]
            root.bind_all("<Control-Alt-Shift-U>", self._trigger_unlock)
            root.bind_all("<Control-Alt-Shift-u>", self._trigger_unlock)
            root.after(750, self._enforce_topmost)
            log.info("Privacy curtain active on %s monitor(s); affinity_failures=%s",
                     len(self._hwnds), len(self._affinity_failures))
            self._ready.set()
            root.mainloop()
        except Exception:
            log.exception("Privacy curtain UI failed")
            self._stop_flag.set()
        finally:
            self._ready.set()
            with self._lock:
                self._active = False
                self._root = None
                self._windows = []
                self._hwnds = []
            self._stop_flag.set()
            self._signal_hotkey_stop()
            log.info("Privacy curtain UI thread stopped")


PrivacyOverlayManager = PrivacyBanner
