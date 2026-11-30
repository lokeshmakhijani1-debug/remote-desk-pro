"""Visible privacy overlay with a best-effort global Windows emergency unlock."""

from __future__ import annotations

import ctypes
import os
import threading
import tkinter as tk
from ctypes import wintypes
from typing import Callable, Optional

WDA_EXCLUDEFROMCAPTURE = 0x00000011
SS_BLACKRECT = 0x00000004  # Win32 STATIC-control opaque-black fill style.
WM_HOTKEY = 0x0312
WM_QUIT = 0x0012
EMERGENCY_HOTKEY_ID = 0x5244
EMERGENCY_HOTKEY_MODIFIERS = 0x0002 | 0x0001 | 0x0004


class PrivacyBanner:
    """Manage a visible tkinter privacy overlay and emergency unlock shortcut."""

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
        self._hwnd = 0
        self._thread = None
        self._ready = threading.Event()
        self._stop_flag = threading.Event()
        self._stopped = self._stop_flag
        self._lock = threading.Lock()
        self._hotkey_thread = None
        self._hotkey_thread_id = None

    def start(self, mode: str = "black", **kwargs) -> bool:
        if os.name != "nt":
            return False
        with self._lock:
            self._mode = mode if mode in ("black", "banner") else "black"
            if self._active:
                return True
            self._active = True
            self._ready.clear()
            self._stop_flag.clear()
            self._thread = threading.Thread(target=self._run_tk, daemon=True)
            self._thread.start()
            if os.name == "nt":
                self._hotkey_thread = threading.Thread(
                    target=self._run_hotkey_listener,
                    name="privacy-emergency-hotkey",
                    daemon=True,
                )
                self._hotkey_thread.start()
        if not self._ready.wait(timeout=1.5):
            self.stop()
            return False
        return self._active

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
            pass

    def stop(self) -> bool:
        with self._lock:
            if not self._active:
                self._stop_flag.set()
                self._signal_hotkey_stop()
                return False
            self._active = False
            self._stop_flag.set()
            root = self._root
            self._root = None
            self._hwnd = 0
        self._signal_hotkey_stop()
        if root is not None:
            try:
                root.after(0, root.destroy)
            except Exception:
                try:
                    root.destroy()
                except Exception:
                    pass
        return True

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
        return self._hwnd

    def _trigger_unlock(self, _event=None):
        self.stop()
        if self._on_unlock:
            try:
                self._on_unlock()
            except Exception:
                pass
        return "break"

    def _run_hotkey_listener(self) -> None:
        """Register and process the global shortcut on its own Win32 message thread."""
        if os.name != "nt":
            return

        user32 = None
        registered = False
        try:
            user32 = ctypes.windll.user32
            kernel32 = ctypes.windll.kernel32
            self._hotkey_thread_id = int(kernel32.GetCurrentThreadId())

            # Force creation of this thread's message queue before stop() can post WM_QUIT.
            msg = wintypes.MSG()
            user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 0)
            if self._stop_flag.is_set():
                return

            registered = bool(user32.RegisterHotKey(None, 0x5244, 0x0002 | 0x0001 | 0x0004, ord("U")))
            if not registered:
                return

            while not self._stop_flag.is_set():
                result = user32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if result <= 0:
                    break
                if msg.message == 0x0312 and msg.wParam == 0x5244:
                    self._stop_flag.set()
                    self._trigger_unlock()
                    break
        except Exception:
            # The overlay remains usable if the OS, desktop, or shortcut API is unavailable.
            pass
        finally:
            if registered and user32 is not None:
                try:
                    user32.UnregisterHotKey(None, 0x5244)
                except Exception:
                    pass
            self._hotkey_thread_id = None

    def _run_tk(self) -> None:
        root = None
        try:
            root = tk.Tk()
            self._root = root
            # Build the window while hidden so Windows never briefly activates or
            # flashes the desktop before the non-activating styles are installed.
            root.withdraw()
            root.overrideredirect(True)
            root.attributes("-topmost", True)
            root.configure(bg="#000000")

            if os.name == "nt":
                user32 = ctypes.WinDLL("user32", use_last_error=True)
                vx = user32.GetSystemMetrics(76)
                vy = user32.GetSystemMetrics(77)
                vw = user32.GetSystemMetrics(78) or root.winfo_screenwidth()
                vh = user32.GetSystemMetrics(79) or root.winfo_screenheight()
                root.geometry(f"{vw}x{vh}+{vx}+{vy}")
                root.update_idletasks()

                hwnd = user32.GetParent(root.winfo_id()) or root.winfo_id()
                if not hwnd:
                    raise RuntimeError("Unable to create the privacy overlay window handle")
                self._hwnd = int(hwnd)

                # WS_EX_NOACTIVATE prevents the black overlay from stealing focus
                # (the source of the laptop's focus flicker); TOOLWINDOW keeps it
                # out of the task switcher, and LAYERED makes the opaque fill explicit.
                get_window_long = getattr(user32, "GetWindowLongPtrW", user32.GetWindowLongW)
                set_window_long = getattr(user32, "SetWindowLongPtrW", user32.SetWindowLongW)
                get_window_long.argtypes = [wintypes.HWND, ctypes.c_int]
                get_window_long.restype = ctypes.c_ssize_t
                set_window_long.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                set_window_long.restype = ctypes.c_ssize_t
                GWL_EXSTYLE = -20
                WS_EX_TOOLWINDOW = 0x00000080
                WS_EX_LAYERED = 0x00080000
                WS_EX_NOACTIVATE = 0x08000000
                ex_style = get_window_long(hwnd, GWL_EXSTYLE)
                set_window_long(
                    hwnd,
                    GWL_EXSTYLE,
                    ex_style | WS_EX_TOOLWINDOW | WS_EX_LAYERED | WS_EX_NOACTIVATE,
                )
                user32.SetLayeredWindowAttributes.argtypes = [
                    wintypes.HWND, wintypes.DWORD, ctypes.c_ubyte, wintypes.DWORD,
                ]
                user32.SetLayeredWindowAttributes.restype = wintypes.BOOL
                if not user32.SetLayeredWindowAttributes(hwnd, 0, 255, 0x0002):
                    raise OSError(
                        ctypes.get_last_error(),
                        "Unable to set the privacy overlay to fully opaque",
                    )

                # Never blank the physical display unless Windows confirms the
                # overlay is excluded from screen capture; otherwise the viewer
                # could receive the black overlay instead of the real desktop.
                user32.SetWindowDisplayAffinity.argtypes = [wintypes.HWND, wintypes.DWORD]
                user32.SetWindowDisplayAffinity.restype = wintypes.BOOL
                if not user32.SetWindowDisplayAffinity(hwnd, WDA_EXCLUDEFROMCAPTURE):
                    raise OSError(
                        ctypes.get_last_error(),
                        "Windows could not exclude the privacy overlay from capture",
                    )

                root.deiconify()
                root.update_idletasks()
                user32.SetWindowPos.argtypes = [
                    wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, ctypes.c_int, wintypes.UINT,
                ]
                user32.SetWindowPos.restype = wintypes.BOOL
                HWND_TOPMOST = wintypes.HWND(-1)
                SWP_NOACTIVATE = 0x0010
                SWP_SHOWWINDOW = 0x0040
                SWP_FRAMECHANGED = 0x0020
                if not user32.SetWindowPos(
                    hwnd, HWND_TOPMOST, vx, vy, vw, vh,
                    SWP_NOACTIVATE | SWP_SHOWWINDOW | SWP_FRAMECHANGED,
                ):
                    raise OSError(ctypes.get_last_error(), "Unable to show the privacy overlay")
            else:
                root.geometry(
                    f"{root.winfo_screenwidth()}x{root.winfo_screenheight()}+0+0"
                )
                root.deiconify()

            root.bind_all("<Control-Alt-Shift-U>", self._trigger_unlock)
            root.bind_all("<Control-Alt-Shift-u>", self._trigger_unlock)
            self._ready.set()
            root.mainloop()
        except Exception:
            # Fail closed: the host agent stays usable and the viewer is never
            # told that the physical display is blanked unless capture exclusion
            # and the non-activating overlay both succeeded.
            self._stop_flag.set()
            self._signal_hotkey_stop()
        finally:
            self._ready.set()
            with self._lock:
                self._active = False
                self._root = None
                self._hwnd = 0
            self._stop_flag.set()
            self._signal_hotkey_stop()


PrivacyOverlayManager = PrivacyBanner
