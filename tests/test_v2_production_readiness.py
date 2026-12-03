"""Production-readiness contracts for adaptive streaming and host OS controls."""
import base64
import ctypes
import json
import sys
from pathlib import Path

import backend.main as relay
from agent import host_controls
from agent.screen_stream import ScreenStreamPolicy

ROOT = Path(__file__).resolve().parents[1]


def test_static_screen_frames_are_dropped_but_first_and_changed_frames_are_sent():
    policy = ScreenStreamPolicy()
    assert policy.should_send_frame(False, False, initial_frame=True)
    assert policy.should_send_frame(True, False)
    assert policy.should_send_frame(False, True)
    assert not policy.should_send_frame(False, False)


def test_screen_frame_cadence_ramps_down_on_motion_and_back_to_idle():
    policy = ScreenStreamPolicy()
    policy.interval_seconds = 1.0
    first = policy.next_interval(changed=True)
    second = policy.next_interval(changed=True)
    assert 0.22 <= second < first < 1.0
    idle = policy.next_interval(changed=False)
    assert second < idle <= 1.0
    policy.set_quality("low_data")
    for _ in range(20):
        idle = policy.next_interval(changed=False)
    assert idle == 1.25


def test_websocket_limit_accepts_bounded_base64_file_chunks():
    raw_chunk = b"x" * (256 * 1024)
    event = {
        "type": "transfer_chunk",
        "transfer_id": "12345678-1234-5678-1234-567812345678",
        "offset": 0,
        "data": base64.b64encode(raw_chunk).decode("ascii"),
    }
    payload = json.dumps(event)
    assert relay.MAX_FILE_BYTES == 5 * 1024 * 1024 * 1024
    assert relay.MAX_FILE_CHUNK_BYTES >= len(raw_chunk)
    assert len(payload.encode("utf-8")) < relay.MAX_WS_TEXT_BYTES
    assert relay.websocket_payload_within_limit(payload)
    assert not relay.websocket_payload_within_limit(payload + ("x" * relay.MAX_WS_TEXT_BYTES))


def test_remote_privacy_control_is_strictly_typed_and_rejects_extra_fields():
    valid = {"type": "control", "event": "privacy_screen", "enabled": True, "mode": "black"}
    assert relay.validate_control(valid)
    assert not relay.validate_control({**valid, "unexpected": "value"})
    assert not relay.validate_control({**valid, "enabled": 1})
    assert not relay.validate_control({**valid, "mode": "arbitrary"})


def test_remote_shortcut_and_power_actions_are_allowlisted():
    for action in ("lock", "sleep", "restart"):
        assert relay.validate_control({"type": "control", "event": "host_action", "action": action})
    assert not relay.validate_control({"type": "control", "event": "host_action", "action": "shutdown"})
    for shortcut in ("copy", "paste", "alt_tab", "show_desktop", "escape"):
        assert relay.validate_control({"type": "control", "event": "shortcut", "name": shortcut})
    assert not relay.validate_control({"type": "control", "event": "shortcut", "name": "arbitrary"})


def test_windows_only_hooks_fail_closed_on_linux(monkeypatch):
    monkeypatch.setattr(host_controls.os, "name", "posix")
    assert host_controls.set_local_input_locked(True) is False
    assert host_controls.perform_power_action("lock")["success"] is False
    assert host_controls.perform_power_action("sleep")["success"] is False
    assert host_controls.schedule_agent_restart() is False
    assert host_controls.perform_shortcut("copy") is False
    assert host_controls.local_input_is_locked() is False



def test_windows_input_lock_watchdog_unblocks_on_the_owning_thread(monkeypatch):
    calls = []

    class FakeUser32:
        def BlockInput(self, enabled):
            calls.append(bool(enabled))
            return 1

    monkeypatch.setattr(host_controls.os, "name", "nt")
    monkeypatch.setattr(ctypes, "WinDLL", lambda *args, **kwargs: FakeUser32(), raising=False)
    assert host_controls.set_local_input_locked(True, timeout_seconds=15) is True
    assert host_controls.local_input_is_locked() is True
    assert calls == [True]
    assert host_controls.set_local_input_locked(False) is True
    assert calls == [True, False]
    assert host_controls.local_input_is_locked() is False


def test_monitor_enumeration_has_headless_fallback(monkeypatch):
    monkeypatch.setitem(sys.modules, "mss", None)
    assert host_controls.enumerate_monitors() == []


def test_frontend_large_file_hash_is_incremental_and_no_whole_file_digest():
    source = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    hasher = (ROOT / "frontend" / "src" / "sha256.ts").read_text(encoding="utf-8")
    assert 'import {sha256Blob} from "./sha256"' in source
    assert "await sha256Blob(file" in source
    assert "file.arrayBuffer()" not in source
    assert "blob.arrayBuffer()" not in source
    assert "blob.slice(offset" in hasher
    assert "chunkSize = 1024 * 1024" in hasher
    host = (ROOT / "agent" / "host_agent.py").read_text(encoding="utf-8")
    assert "policy.should_send_frame" in host
    assert "if should_send:" in host


def test_session_refresh_and_reconnect_paths_remain_wired():
    backend = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    frontend = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert '@app.post("/api/devices/refresh-session")' in backend
    assert '"/api/devices/refresh-session"' in frontend
    assert "Math.pow(2,Math.min(next-1,4))" in frontend
    assert "audioReconnectWanted.current=audioReconnectWanted.current||audioCallWantedRef.current" in frontend
    assert "sessionRef.current??s" in frontend
    assert "sessionRef.current=nextSession" in frontend
    assert "qualityModeRef.current" in frontend
    assert "selectedMonitorRef.current" in frontend
    assert "navigator.storage.persist()" in frontend


def test_pwa_manifest_and_service_worker_keep_realtime_endpoints_network_only():
    manifest = json.loads((ROOT / "frontend" / "public" / "manifest.json").read_text(encoding="utf-8"))
    worker = (ROOT / "frontend" / "public" / "sw.js").read_text(encoding="utf-8")
    assert manifest["display"] == "standalone"
    assert {icon["sizes"] for icon in manifest["icons"]} >= {"192x192", "512x512"}
    assert 'url.pathname.startsWith("/api/")' in worker
    assert 'url.pathname.startsWith("/ws/")' in worker
    assert "navigator.serviceWorker.register" in (ROOT / "frontend" / "src" / "main.tsx").read_text(encoding="utf-8")
