import hashlib
import json
import sys
import time
import types
from pathlib import Path
import pytest

from agent import privacy_overlay
from agent.privacy_overlay import PrivacyBanner
from agent.session_recorder import SessionRecorder


def test_privacy_banner_is_disabled_off_windows(monkeypatch):
    monkeypatch.setattr(privacy_overlay.os, "name", "posix")
    banner = PrivacyBanner()
    assert banner.start() is False
    banner.stop()


def test_session_recorder_writes_mp4_and_audit_hash(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr("agent.session_recorder.RECORDING_DIR", tmp_path)

    class FakeWriter:
        def __init__(self, path):
            self.path = Path(path)
        def send(self, frame):
            if frame is not None:
                with self.path.open("ab") as stream:
                    stream.write(frame)
        def close(self):
            self.path.touch(exist_ok=True)

    class FakeCapture:
        monitors = [{}, {"left": 0, "top": 0, "width": 2, "height": 2}]
        def __enter__(self):
            return self
        def __exit__(self, *_args):
            return False
        def grab(self, _monitor):
            return types.SimpleNamespace(rgb=b"\x01" * 12)

    fake_mss = types.ModuleType("mss")
    fake_mss.mss = FakeCapture
    fake_ffmpeg = types.ModuleType("imageio_ffmpeg")
    fake_ffmpeg.write_frames = lambda path, *_args, **_kwargs: FakeWriter(path)
    monkeypatch.setitem(sys.modules, "mss", fake_mss)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", fake_ffmpeg)

    recorder = SessionRecorder("123456789", "42", fps=10)
    recorder.start()
    time.sleep(0.05)
    recorder.stop()

    assert recorder.path.exists()
    expected = hashlib.sha256(recorder.path.read_bytes()).hexdigest()
    assert recorder.sha256 == expected
    events = [json.loads(line) for line in recorder.audit_path.read_text(encoding="utf-8").splitlines()]
    assert [event["event"] for event in events] == ["session_started", "session_ended"]
    assert events[-1]["viewer_id"] == "42"
    assert events[-1]["sha256"] == expected


@pytest.mark.skipif(sys.platform != "win32", reason="Native Win32 privacy overlay requires a Windows runner")
def test_privacy_banner_starts_and_stops_with_emergency_unlock_binding(monkeypatch):
    import threading

    stopped = threading.Event()
    class FakeRoot:
        def withdraw(self): pass
        def bind_all(self, *_args): pass
        def mainloop(self): stopped.wait(2)
        def after(self, delay, callback):
            if delay == 0:
                callback()
        def destroy(self): stopped.set()

    class FakeWidget:
        def __init__(self, *_args, **_kwargs): pass
        def place(self, **_kwargs): pass
        def pack(self, **_kwargs): pass

    fake_tk = types.ModuleType("tkinter")
    fake_tk.Tk = FakeRoot
    fake_tk.Frame = FakeWidget
    fake_tk.Label = FakeWidget
    monkeypatch.setattr(privacy_overlay.os, "name", "nt")
    # privacy_overlay imports tkinter at module load; replacing sys.modules alone
    # leaves the real Tcl interpreter bound to the background UI thread.
    monkeypatch.setattr(privacy_overlay, "tk", fake_tk)
    monkeypatch.setattr(privacy_overlay, "_monitor_rectangles", lambda: [(0, 0, 1280, 720)])
    monkeypatch.setattr(PrivacyBanner, "_configure_window", lambda self, window, rect: 1001)
    monkeypatch.setattr(PrivacyBanner, "_top_level_hwnd", lambda self, window: 1001)

    banner = PrivacyBanner()
    assert banner.start() is True
    assert banner._thread is not None and banner._thread.is_alive()
    banner.stop()
    assert banner._stopped.is_set()
