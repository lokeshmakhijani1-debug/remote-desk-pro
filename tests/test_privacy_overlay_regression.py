"""Regression coverage for the non-activating privacy overlay."""
from pathlib import Path

from agent import privacy_overlay


def test_privacy_overlay_never_requests_foreground_activation():
    source = Path(privacy_overlay.__file__).read_text(encoding="utf-8")
    assert "WS_EX_NOACTIVATE" in source
    assert "SWP_NOACTIVATE" in source
    assert "focus_force" not in source


def test_privacy_overlay_is_a_safe_noop_without_windows_desktop(monkeypatch):
    monkeypatch.setattr(privacy_overlay.os, "name", "posix")
    overlay = privacy_overlay.PrivacyBanner()
    assert overlay.start(mode="black") is False
    assert overlay.active is False
    assert overlay.stop() is False
