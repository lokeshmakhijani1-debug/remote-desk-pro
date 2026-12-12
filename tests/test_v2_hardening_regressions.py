import threading
import time

import numpy as np
import pytest
from fastapi import HTTPException

from backend.main import _private_workflow_payload
from agent.audio_session import AudioSession
from agent.session_recorder import SessionRecorder
from agent import vision, workflow_schema


def test_backend_accepts_v2_but_requires_explicit_text_opt_in():
    payload = {"schema_version": 2, "coordinate_space": "normalized_0_to_1",
               "steps": [{"action": "click", "target": {"coordinates": {"x": 0.2, "y": 0.4}}}]}
    assert _private_workflow_payload(payload)["schema_version"] == 2
    payload["steps"] = [{"action": "text", "value": "hello"}]
    with pytest.raises(HTTPException):
        _private_workflow_payload(payload)
    payload["steps"][0]["text_opt_in"] = True
    assert _private_workflow_payload(payload)["privacy"]["typed_text_recorded"] is True


def test_backend_v2_rejects_sensitive_extract_and_invalid_verify():
    payload = {"schema_version": 2, "steps": [{"action": "extract", "extract_to": "password_value"}]}
    with pytest.raises(HTTPException):
        _private_workflow_payload(payload)
    payload = {"schema_version": 2, "steps": [{"action": "click", "verify": {"type": "unknown", "expected": "ok"}}]}
    with pytest.raises(HTTPException):
        _private_workflow_payload(payload)


def test_run_specific_workflow_paths_and_failure_retention(tmp_path):
    first = workflow_schema.remote_workflow_path(tmp_path, 7, "run-alpha-123")
    second = workflow_schema.remote_workflow_path(tmp_path, 7, "run-beta-456")
    assert first != second
    first.write_text("{}", encoding="utf-8")
    assert not workflow_schema.cleanup_after_replay(first, {"status": "failed"})
    assert first.exists()
    assert workflow_schema.cleanup_after_replay(first, {"status": "completed"})
    assert not first.exists()


def test_recording_text_is_opt_in_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr("agent.session_recorder.RECORDING_DIR", tmp_path)
    recorder = SessionRecorder("123", "viewer")
    assert recorder.text_opt_in is False


def test_ollama_vision_is_local_only_and_offline_fallback(monkeypatch):
    monkeypatch.setenv("OLLAMA_URL", "https://example.com")
    assert vision.settings()[2] is False
    monkeypatch.setenv("OLLAMA_URL", "http://localhost:11434")
    def offline(*args, **kwargs):
        raise OSError("Ollama offline")
    assert vision.ask("locate button", opener=offline, capture=lambda: "c2NyZWVu") is None


def test_audio_speaker_write_and_close_are_serialized():
    session = AudioSession(object())
    entered = threading.Event()
    release = threading.Event()
    closed = threading.Event()

    class Output:
        def start(self): pass
        def write(self, payload):
            entered.set()
            assert release.wait(2)
        def stop(self): pass
        def close(self): closed.set()

    class Sound:
        def query_devices(self, device): return {"max_output_channels": 2}
        def OutputStream(self, **kwargs): return Output()

    session._sounddevice = Sound()
    session._output_device_candidates = [None]
    writer = threading.Thread(target=session._write_output, args=(np.zeros((2, 2), dtype=np.float32),))
    writer.start()
    assert entered.wait(1)
    closer = threading.Thread(target=session._close_output)
    closer.start()
    time.sleep(0.05)
    assert not closed.is_set()
    release.set()
    writer.join(2)
    closer.join(2)
    assert closed.is_set()
    assert not writer.is_alive() and not closer.is_alive()
