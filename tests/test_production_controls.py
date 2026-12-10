from pathlib import Path

from agent.host_controls import (
    SHORTCUTS,
    enumerate_monitors,
    local_input_is_locked,
    perform_power_action,
    perform_shortcut,
    set_local_input_locked,
)
from agent.screen_stream import ScreenStreamPolicy
from backend.main import validate_control

ROOT = Path(__file__).resolve().parents[1]


def test_adaptive_screen_policy_throttles_static_frames_and_ramps_on_motion():
    policy = ScreenStreamPolicy()
    first = policy.next_interval(changed=True)
    assert first == 0.22
    idle = policy.next_interval(changed=False)
    assert idle > first
    for _ in range(20):
        idle = policy.next_interval(changed=False)
    assert idle == 1.0
    resumed = policy.next_interval(changed=True)
    assert 0.22 < resumed < idle
    assert policy.next_interval(changed=True) < resumed
    for _ in range(4):
        resumed = policy.next_interval(changed=True)
    assert resumed == 0.22


def test_low_data_screen_policy_uses_smaller_capture_and_lower_frame_rate():
    policy = ScreenStreamPolicy()
    assert policy.set_quality("low_data")
    assert policy.capture_options() == ((1280, 720), 44)
    assert policy.next_interval(changed=True) == 0.34
    for _ in range(20):
        idle = policy.next_interval(changed=False)
    assert idle == 1.25
    assert not policy.set_quality("ultra")


def test_host_control_os_apis_have_safe_headless_fallbacks(monkeypatch):
    monkeypatch.setattr(set_local_input_locked.__globals__['os'], 'name', 'posix')
    assert isinstance(enumerate_monitors(), list)
    assert perform_shortcut("not-allowlisted") is False
    assert set_local_input_locked(True) is False
    assert local_input_is_locked() is False
    assert perform_power_action("lock")["success"] is False


def test_mobile_shortcut_allowlist_is_fixed_and_minimal():
    assert SHORTCUTS == {
        "copy": ("ctrl", "c"),
        "paste": ("ctrl", "v"),
        "alt_tab": ("alt", "tab"),
        "show_desktop": ("win", "d"),
        "escape": ("esc",),
    }


def test_backend_accepts_only_bounded_new_host_control_messages():
    assert validate_control({"type":"control","event":"screen_quality","quality":"low_data"})
    assert validate_control({"type":"control","event":"monitor_set","index":2})
    assert validate_control({"type":"control","event":"input_lock","enabled":True,"timeout_seconds":90})
    assert validate_control({"type":"control","event":"host_action","action":"restart"})
    assert validate_control({"type":"control","event":"shortcut","name":"alt_tab"})
    assert not validate_control({"type":"control","event":"host_action","action":"shell"})
    assert not validate_control({"type":"control","event":"monitor_set","index":999})
    assert not validate_control({"type":"control","event":"input_lock","enabled":True,"timeout_seconds":999})
    assert not validate_control({"type":"control","event":"shortcut","name":"powershell"})


def test_refresh_session_requires_a_validated_existing_viewer_session():
    source = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert '@app.post("/api/devices/refresh-session")' in source
    assert 'previous.get("sub") != f"viewer:{user.id}:{device.device_id}"' in source


def test_touch_modes_pinch_zoom_clipboard_and_auto_reconnect_contracts():
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert 'touchMode==="direct"' in app and "value={touchMode}" in app
    assert 'gesture.current={mode:"pinch"' in app and "Math.hypot(points[1].x-points[0].x" in app
    assert "audioCallWantedRef.current" in app and "audioReconnectWanted.current" in app
    assert "clipboard_update" in app and "clipboard_paste" in app
    assert "Math.random()*0.4" in app


def test_pwa_worker_never_caches_authenticated_api_or_websocket_traffic():
    worker = (ROOT / "frontend" / "public" / "sw.js").read_text(encoding="utf-8")
    manifest = (ROOT / "frontend" / "public" / "manifest.json").read_text(encoding="utf-8")
    assert 'url.pathname.startsWith("/api/")' in worker
    assert 'url.pathname.startsWith("/ws/")' in worker
    assert '"display": "standalone"' in manifest
    assert '"sizes": "192x192"' in manifest and '"sizes": "512x512"' in manifest


def test_large_file_transfer_contract_retains_five_gib_limit_and_ack_resume():
    app = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    host = (ROOT / "agent" / "host_agent.py").read_text(encoding="utf-8")
    assert "file.size>5368709120" in app
    assert "transfer_resume_req" in app and "transfer_ack" in app
    assert "EndpointFileReceiver" in host and "transfer_resume_req" in host


def test_host_input_lock_is_always_released_on_session_cleanup_and_remote_injection_passes():
    host = (ROOT / "agent" / "host_agent.py").read_text(encoding="utf-8")
    controls = (ROOT / "agent" / "host_controls.py").read_text(encoding="utf-8")
    assert "set_local_input_locked(False)" in host
    assert "set_privacy_input_locked(False)" in host
    assert "LLKHF_INJECTED" in controls
    assert "LLMHF_INJECTED" in controls
    assert "PostThreadMessageW" in controls
    assert "threading.Timer(timeout, lambda: set_privacy_input_locked(False))" in controls
    assert "BlockInput(" not in controls
