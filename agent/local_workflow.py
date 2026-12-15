"""Local-only keyboard/mouse capture for standalone Device 1 workflows."""
from __future__ import annotations
import logging
import os
import queue
import threading
from typing import Any

log = logging.getLogger("remote-desk-agent.local-workflow")

class LocalWorkflowCapture:
    """Capture local input events into WorkflowRecorder without relay/pairing."""
    def __init__(self, recorder, *, queue_size: int = 2048):
        self.recorder = recorder
        self._events: queue.Queue = queue.Queue(maxsize=queue_size)
        self._stop = threading.Event()
        self._worker = None
        self._mouse = None
        self._keyboard = None
        self._bounds = (0, 0, 0, 0)
        self._text_opt_in = False
        self.failure_reason = None
        self.dropped_events = 0

    @property
    def active(self):
        return self._worker is not None and self._worker.is_alive() and not self._stop.is_set()

    def _enqueue(self, event: dict[str, Any]):
        if self._stop.is_set():
            return
        try:
            self._events.put_nowait(event)
        except queue.Full:
            self.dropped_events += 1
            self.failure_reason = "Local recording event queue is full; some events were dropped."
            log.error(self.failure_reason)

    @staticmethod
    def _key_name(key):
        char = getattr(key, "char", None)
        if isinstance(char, str) and len(char) == 1:
            return char
        name = str(getattr(key, "name", "") or str(key).replace("Key.", ""))
        name = name.casefold().replace("_l", "").replace("_r", "")
        aliases = {"cmd": "win", "windows": "win", "ctrl": "ctrl", "control": "ctrl",
                   "alt": "alt", "shift": "shift", "return": "enter", "escape": "esc",
                   "page_up": "pageup", "page_down": "pagedown", "space": "space"}
        return aliases.get(name, name)

    def start(self, *, text_opt_in: bool = False):
        if self.active:
            return
        if self._worker is not None and self._worker.is_alive():
            raise RuntimeError("The previous local workflow recorder is still flushing its event queue.")
        from pynput import keyboard, mouse
        try:
            from agent.virtual_desktop import get_virtual_bounds
        except ImportError:
            from virtual_desktop import get_virtual_bounds
        left, top, width, height = get_virtual_bounds()
        if width <= 1 or height <= 1:
            raise RuntimeError("Virtual desktop dimensions are unavailable.")
        self._bounds = (int(left), int(top), int(width), int(height))
        self._text_opt_in = text_opt_in is True
        self.failure_reason = None
        self.dropped_events = 0
        self._stop.clear()
        self.recorder.set_enabled(True, text_opt_in=self._text_opt_in)
        self._worker = threading.Thread(target=self._consume, name="RDPLocalWorkflowWriter", daemon=True)
        self._worker.start()

        def on_click(x, y, button, pressed):
            if not pressed:
                return
            try:
                from agent.virtual_desktop import normalize_point
            except ImportError:
                from virtual_desktop import normalize_point
            point = normalize_point(x, y, self._bounds)
            if point is None:
                return
            nx, ny = point
            name = str(button).replace("Button.", "").lower()
            index = {"left": 0, "middle": 1, "right": 2}.get(name)
            if index is None:
                return
            self._enqueue({"event": "mouse_down", "x": nx, "y": ny, "button": index})

        def on_scroll(x, y, dx, dy):
            try:
                from agent.virtual_desktop import normalize_point
            except ImportError:
                from virtual_desktop import normalize_point
            point = normalize_point(x, y, self._bounds)
            if point is None:
                return
            nx, ny = point
            self._enqueue({"event": "mouse_scroll", "x": nx, "y": ny, "deltaX": float(dx) * 120,
                           "deltaY": float(dy) * 120})

        def on_press(key):
            name = self._key_name(key)
            if self._text_opt_in and len(name) == 1:
                self._enqueue({"event": "text", "value": name})
            else:
                self._enqueue({"event": "key_down", "key": name})

        def on_release(key):
            name = self._key_name(key)
            if len(name) != 1:
                self._enqueue({"event": "key_up", "key": name})

        try:
            self._mouse = mouse.Listener(on_click=on_click, on_scroll=on_scroll)
            self._keyboard = keyboard.Listener(on_press=on_press, on_release=on_release)
            self._mouse.start()
            self._keyboard.start()
        except Exception:
            self.stop()
            raise
        log.info("Local workflow recording started on Device 1 (text_opt_in=%s).", self._text_opt_in)

    def _consume(self):
        com_initialized = False
        if os.name == "nt":
            try:
                import pythoncom
                pythoncom.CoInitialize()
                com_initialized = True
            except Exception:
                log.warning("Local workflow worker could not initialize Windows COM; UIA anchors may be unavailable.", exc_info=True)
        try:
            while True:
                event = self._events.get()
                try:
                    if event is None:
                        return
                    self.recorder.record_control(event)
                except Exception as exc:
                    self.failure_reason = f"Recording event failed: {type(exc).__name__}: {exc}"
                    log.exception(self.failure_reason)
                finally:
                    self._events.task_done()
        finally:
            if com_initialized:
                try:
                    import pythoncom
                    pythoncom.CoUninitialize()
                except Exception:
                    log.debug("Local workflow worker COM cleanup failed", exc_info=True)

    def stop(self):
        if self._stop.is_set() and self._worker is None:
            return self.recorder.last_saved
        self._stop.set()
        for listener in (self._mouse, self._keyboard):
            if listener is not None:
                try:
                    listener.stop()
                    listener.join(timeout=2.0)
                except Exception:
                    log.debug("Local input listener shutdown failed", exc_info=True)
        self._mouse = self._keyboard = None
        worker = self._worker
        worker_stopped = worker is None
        if worker is not None and worker.is_alive():
            try:
                self._events.put(None, timeout=2.0)
                worker.join(timeout=30.0)
                worker_stopped = not worker.is_alive()
            except queue.Full:
                self.failure_reason = "Recorder worker queue did not drain before shutdown."
                log.error(self.failure_reason)
        self._worker = None if worker_stopped else worker
        if not worker_stopped:
            self.failure_reason = self.failure_reason or "Recorder worker is still flushing; start another recording only after it exits."
            log.error(self.failure_reason)
        saved = self.recorder.set_enabled(False)
        if self.dropped_events and not self.failure_reason:
            self.failure_reason = f"{self.dropped_events} recording event(s) were dropped."
        if self.failure_reason:
            log.error("Local workflow finished with failure_reason=%s", self.failure_reason)
        else:
            log.info("Local workflow saved: %s", saved)
        return saved
