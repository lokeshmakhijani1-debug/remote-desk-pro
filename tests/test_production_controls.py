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
    assert policy.next_interval(changed=True) == 0.22


def test_low_data_screen_policy_uses_smaller_capture_and_lower_frame_rate():
    policy = ScreenStreamPolicy()
    assert policy.set_quality("low_data")
    assert policy.capture_options() == ((1280, 720), 44)
    assert policy.next_interval(changed=True) == 0.34
    for _ in range(20):
        idle = policy.next_interval(changed=False)
    assert idle == 1.25
    assert not policy.set_quality("ultra")


def test_host_control_os_apis_have_safe_headless_fallbacks():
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
