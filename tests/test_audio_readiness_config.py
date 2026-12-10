"""Readiness assertions for browser and host WebRTC audio configuration."""
from pathlib import Path

from agent.audio_session import (
    DEFAULT_AUDIO_ICE_SERVERS,
    OPUS_MAX_AVERAGE_BITRATE,
    build_audio_rtc_configuration,
    limit_opus_sdp_bitrate,
)

ROOT = Path(__file__).resolve().parents[1]


def test_browser_audio_capture_enables_acoustic_echo_protection_and_stun():
    source = (ROOT / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert 'echoCancellation:{ideal:"all"}' in source
    assert "event.streams?.[0]||new MediaStream([event.track])" in source
    assert "element.srcObject=remoteStream" in source
    assert "noiseSuppression:{ideal:true}" in source
    assert "autoGainControl:{ideal:true}" in source
    assert "viewerSocketAuthenticated.current" in source
    assert "Wait until the Windows host approves this authenticated session" in source
    assert 'urls:"stun:stun.l.google.com:19302"' in source
    assert "maxBitrate=28000" in source
    assert "configureAudioPeerConnection" in source
    assert "iceRestart:true" in source
    assert "jitterBufferTarget=60" in source
    assert "lossRate*600" in source
    assert "iceCandidatePoolSize:4" in source
    api_source = (ROOT / "frontend" / "src" / "api.ts").read_text(encoding="utf-8")
    assert "remote-desk-pro-production.up.railway.app" in api_source
    assert "new URL(path,API_ORIGIN)" in api_source


def test_host_agent_uses_public_stun_configuration():
    source = (ROOT / "agent" / "host_agent.py").read_text(encoding="utf-8")
    backend_source = (ROOT / "backend" / "main.py").read_text(encoding="utf-8")
    assert backend_source.count("resolve_ice_servers()") >= 2
    assert "build_ice_servers" in (ROOT / "backend" / "ice.py").read_text(encoding="utf-8")
    assert "DEFAULT_AUDIO_ICE_SERVERS" in source
    assert "AudioSession(ws, ice_servers=audio_ice_servers)" in source
    assert 'response.get("ice_servers") or DEFAULT_AUDIO_ICE_SERVERS' in source
    assert "_request_audio_call_consent()" in source
    assert "_start_audio_control_panel" in source
    assert "_native_audio_call_consent" in source
    assert "_AUDIO_UI_READY" in source
    assert "secondary Tk panel disabled" in source
    assert "threading.Thread(target=run_ui" not in source
    assert DEFAULT_AUDIO_ICE_SERVERS == ("stun:stun.l.google.com:19302",)


def test_aiortc_configuration_contains_public_stun_server():
    configuration = build_audio_rtc_configuration()
    assert len(configuration.iceServers) == 1
    assert configuration.iceServers[0].urls == "stun:stun.l.google.com:19302"


def test_aiortc_configuration_preserves_turn_credentials_from_server_payload():
    configuration = build_audio_rtc_configuration([{
        "urls": "turn:turn.example.test:3478",
        "username": "staging-user",
        "credential": "staging-credential",
    }])
    assert len(configuration.iceServers) == 1
    assert configuration.iceServers[0].urls == "turn:turn.example.test:3478"
    assert configuration.iceServers[0].username == "staging-user"
    assert configuration.iceServers[0].credential == "staging-credential"


def test_host_opus_sdp_advertises_28_kbps_cap_and_fec():
    sdp = (
        "v=0\r\n"
        "m=audio 9 UDP/TLS/RTP/SAVPF 96\r\n"
        "a=rtpmap:96 opus/48000/2\r\n"
        "a=fmtp:96 useinbandfec=1;stereo=0\r\n"
    )
    optimized = limit_opus_sdp_bitrate(sdp)
    assert f"maxaveragebitrate={OPUS_MAX_AVERAGE_BITRATE}" in optimized
    assert "useinbandfec=1" in optimized
    assert "stereo=0" in optimized
    assert "maxaveragebitrate=28000" in optimized


def test_windows_one_click_script_handles_port_venv_backend_and_agent():
    script = (ROOT / "scripts" / "run_v2_local_test.bat").read_text(encoding="utf-8")
    for required in (
        "netstat -ano",
        "taskkill /PID",
        ".venv\\Scripts\\python.exe",
        "venv\\Scripts\\python.exe",
        "uvicorn backend.main:app",
        "--port 8000",
        "RemoteDeskPro-Agent.exe",
        "agent\\host_agent.py",
    ):
        assert required.lower() in script.lower()


def test_turn_rest_credentials_are_short_lived_and_signed():
    import base64
    import hashlib
    import hmac
    from types import SimpleNamespace
    from backend.config import build_ice_servers
    config = SimpleNamespace(
        stun_url="stun:stun.example.test:3478",
        turn_url="turn:relay.example.test:3478,turns:relay.example.test:5349",
        turn_username="",
        turn_credential="",
        turn_shared_secret="test-shared-secret",
        turn_credential_ttl_seconds=900,
    )
    servers = build_ice_servers(config, now=1000)
    assert servers[0] == {"urls": "stun:stun.example.test:3478"}
    username = "1900:remote-desk-pro"
    expected = base64.b64encode(hmac.new(b"test-shared-secret", username.encode(), hashlib.sha1).digest()).decode()
    assert servers[1]["username"] == username
    assert servers[1]["credential"] == expected
    assert servers[2]["username"] == username
    assert servers[2]["credential"] == expected


def test_turn_without_credentials_is_omitted_instead_of_emitting_invalid_ice_config():
    from types import SimpleNamespace
    from backend.config import build_ice_servers
    config = SimpleNamespace(
        stun_url="stun:stun.example.test:3478",
        turn_url="turn:relay.example.test:3478",
        turn_username="",
        turn_credential="",
        turn_shared_secret="",
        turn_credential_ttl_seconds=900,
    )
    assert build_ice_servers(config, now=1000) == [{"urls": "stun:stun.example.test:3478"}]
