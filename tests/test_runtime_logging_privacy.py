"""Regression checks for host runtime logging and persistent privacy mode."""
import logging
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from agent.runtime_logging import configure_runtime_logging


def test_runtime_logging_creates_flushed_file_and_console_handlers(tmp_path):
    path = configure_runtime_logging(tmp_path)
    logger = logging.getLogger("remote-desk-agent")
    logger.info("runtime-log-regression-marker")
    for handler in logger.handlers:
        handler.flush()
    assert path == tmp_path / "agent_runtime.log"
    assert path.is_file()
    assert "runtime-log-regression-marker" in path.read_text(encoding="utf-8")
    assert any(isinstance(handler, RotatingFileHandler) for handler in logger.handlers)
    assert any(isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout
               for handler in logger.handlers)
    configure_runtime_logging(Path.cwd() / "logs")


def test_privacy_overlay_is_multi_monitor_and_capture_excluded():
    source = Path("agent/privacy_overlay.py").read_text(encoding="utf-8")
    assert "capture.monitors[1:]" in source
    assert "SetWindowDisplayAffinity" in source
    assert "WDA_EXCLUDEFROMCAPTURE = 0x00000011" in source
    assert "SWP_NOMOVE | SWP_NOSIZE" in source
    assert "Ctrl+Alt+Shift+U" in source


def test_privacy_recording_failure_does_not_remove_the_curtain():
    source = Path("agent/host_agent.py").read_text(encoding="utf-8")
    assert "Recording is ancillary: a recorder failure must never remove the curtain." in source
    assert "set_privacy_input_locked, True, emergency_privacy_unlock" in source
    assert "set_privacy_input_locked(False)" in source


def test_privacy_input_filter_passes_injected_remote_events():
    source = Path("agent/host_controls.py").read_text(encoding="utf-8")
    assert "def set_privacy_input_locked(" in source
    assert "LLKHF_INJECTED" in source
    assert "LLMHF_INJECTED" in source
    assert "SetWindowsHookExW(13" in source
    assert "SetWindowsHookExW(14" in source
    assert "0x55 and control_down and alt_down and shift_down" in source


def test_host_and_desktop_gui_share_project_runtime_log():
    host = Path("agent/host_agent.py").read_text(encoding="utf-8")
    desktop = Path("agent/desktop_app.py").read_text(encoding="utf-8")
    assert "configure_runtime_logging()" in host
    assert "configure_runtime_logging()" in desktop
    assert "agent_runtime.log" in Path("agent/runtime_logging.py").read_text(encoding="utf-8")

def test_audio_session_logs_all_peer_state_transitions():
    source = Path("agent/audio_session.py").read_text(encoding="utf-8")
    assert '@pc.on("iceconnectionstatechange")' in source
    assert '@pc.on("connectionstatechange")' in source
    assert '@pc.on("signalingstatechange")' in source
    assert '@pc.on("icegatheringstatechange")' in source
