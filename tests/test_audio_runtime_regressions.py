"""Regression coverage for audio setup responsiveness and inline host controls."""
import asyncio
from pathlib import Path

from agent.audio_session import AudioSession
from agent.privacy_overlay import PrivacyBanner


def test_privacy_overlay_normalizes_integer_and_ctypes_hwnd_values():
    from ctypes import wintypes

    assert PrivacyBanner._handle_value(1234) == 1234
    assert PrivacyBanner._handle_value(wintypes.HWND(5678)) == 5678
    assert PrivacyBanner._handle_value(0) == 0
    assert PrivacyBanner._handle_value(wintypes.HWND()) == 0


def test_privacy_overlay_top_level_lookup_accepts_integer_win32_return(monkeypatch):
    class FakeUser32:
        def GetAncestor(self, _child, _flags):
            return 0

        def GetParent(self, _child):
            return 4321

    class FakeWindow:
        def winfo_id(self):
            return 99

    monkeypatch.setattr(PrivacyBanner, "_user32", staticmethod(lambda: FakeUser32()))
    assert PrivacyBanner._top_level_hwnd(FakeWindow()) == 4321


def test_audio_device_and_microphone_startup_are_offloaded_from_asyncio_loop():
    source = Path("agent/audio_session.py").read_text(encoding="utf-8")
    assert "await asyncio.to_thread(self._prepare_audio_devices)" in source
    assert "await asyncio.to_thread(" in source
    assert "HostMicrophoneTrack, self._sounddevice, self._input_device" in source


def test_audio_signal_send_handles_closed_websocket_without_raising():
    class ConnectionClosedError(Exception):
        pass

    class ClosedSocket:
        closed = True

        async def send(self, _payload):
            raise ConnectionClosedError("keepalive ping timeout")

    async def scenario():
        session = AudioSession(ClosedSocket())
        assert await session._send_signal({"type": "audio_call_offer"}) is False

    asyncio.run(scenario())


def test_audio_signal_send_does_not_hide_unrelated_websocket_errors():
    class BrokenSocket:
        closed = False

        async def send(self, _payload):
            raise OSError("unexpected transport failure")

    async def scenario():
        session = AudioSession(BrokenSocket())
        try:
            await session._send_signal({"type": "audio_call_offer"})
        except OSError as exc:
            assert "unexpected transport failure" in str(exc)
        else:
            raise AssertionError("Unexpected transport error was swallowed")

    asyncio.run(scenario())


def test_host_audio_controls_are_embedded_in_main_window_not_popup():
    host = Path("agent/host_agent.py").read_text(encoding="utf-8")
    desktop = Path("agent/desktop_app.py").read_text(encoding="utf-8")
    assert "_start_audio_control_panel" not in host
    assert "tk.Toplevel" not in host
    assert "set_audio_control_callback" in host
    assert 'text="AUDIO CALL"' in desktop
    assert 'text="Start Call"' in desktop
    assert 'text="Mute Mic"' in desktop
    assert 'text="Hang Up"' in desktop
    assert "incoming_request" in desktop
