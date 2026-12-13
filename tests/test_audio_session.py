"""Headless-safe unit and integration coverage for the host WebRTC audio bridge."""
import asyncio
import sys
import types

import pytest


from agent.audio_session import AudioSession, HostMicrophoneTrack, HostAudioProcessor, audio_device_candidates, resolve_audio_device


@pytest.fixture
def stub_host_ice_addresses(monkeypatch):
    # Keep peer-connection unit tests offline and independent of Win32
    # ifaddr ctypes enumeration and external STUN/network interfaces.
    import aioice.ice
    import ifaddr

    monkeypatch.setattr(aioice.ice, "get_host_addresses",
                        lambda use_ipv4=True, use_ipv6=False: ["127.0.0.1"])
    monkeypatch.setattr(ifaddr, "get_adapters", lambda *args, **kwargs: [])

    async def no_socket_candidates(self, component, addresses, timeout=5):
        return []

    monkeypatch.setattr(aioice.ice.Connection, "get_component_candidates", no_socket_candidates)

    # Audio hardware discovery is not part of SDP negotiation either.
    import agent.audio_session as audio_session
    monkeypatch.setattr(audio_session, "resolve_audio_device", lambda *args, **kwargs: None)
    monkeypatch.setattr(audio_session, "audio_device_candidates", lambda *args, **kwargs: [None])

    class NoAudioHardware:
        def query_devices(self, *args, **kwargs):
            raise OSError("audio hardware disabled in peer-connection unit test")
        def InputStream(self, **kwargs):
            raise OSError("audio hardware disabled in peer-connection unit test")

    monkeypatch.setitem(sys.modules, "sounddevice", NoAudioHardware())
    return ["127.0.0.1"]


def test_microphone_falls_back_to_silence_without_an_audio_device(monkeypatch):
    class MissingDevice:
        def InputStream(self, **_kwargs):
            raise OSError("no physical audio device")

    monkeypatch.setitem(sys.modules, "sounddevice", MissingDevice())
    track = HostMicrophoneTrack()
    assert track._stream is None
    track.enabled = False
    frame = asyncio.run(track.recv())
    assert frame.sample_rate == 48000
    assert frame.samples == 960
    assert bytes(frame.planes[0]) == b"\x00" * frame.planes[0].buffer_size
    track.stop()


def test_microphone_uses_os_default_device_without_hardcoded_index():
    class FakeStream:
        def start(self): pass
        def stop(self): pass
        def close(self): pass
    class FakeSoundDevice:
        def __init__(self): self.kwargs = None
        def InputStream(self, **kwargs):
            self.kwargs = kwargs
            return FakeStream()
    fake = FakeSoundDevice()
    track = HostMicrophoneTrack(sounddevice_module=fake)
    assert fake.kwargs["device"] is None
    assert fake.kwargs["samplerate"] == 48000
    assert fake.kwargs["channels"] == 1
    track.stop()


def test_host_playback_uses_os_default_speaker_and_stereo_48khz():
    import numpy as np
    class FakeOutput:
        def __init__(self, **kwargs): self.kwargs = kwargs; self.written = None
        def start(self): pass
        def write(self, samples): self.written = samples
        def stop(self): pass
        def close(self): pass
    class FakeSoundDevice:
        def __init__(self): self.output = None
        def OutputStream(self, **kwargs):
            self.output = FakeOutput(**kwargs)
            return self.output
    fake = FakeSoundDevice()
    session = AudioSession(websocket=None)
    session._sounddevice = fake
    samples = np.zeros((960, 2), dtype=np.float32)
    session._write_output(samples)
    assert fake.output.kwargs["device"] is None
    assert fake.output.kwargs["samplerate"] == 48000
    assert fake.output.kwargs["channels"] == 2
    assert fake.output.written.shape == (960, 2)
    session._close_output()


def test_audio_session_initializes_shared_echo_processor():
    session = AudioSession(websocket=None)
    assert isinstance(session._audio_processor, HostAudioProcessor)
    track = HostMicrophoneTrack(audio_processor=session._audio_processor)
    assert track._audio_processor is session._audio_processor


def test_host_microphone_mute_is_independent_of_viewer_audio_state():
    session = AudioSession(websocket=None)
    class Track:
        enabled = True
    session.microphone = Track()
    session.set_muted(True)
    assert session.microphone.enabled is False
    session.set_muted(False)
    assert session.microphone.enabled is True


def test_host_can_initiate_audio_offer_and_accept_browser_answer_without_hardware(monkeypatch, stub_host_ice_addresses):
    import json
    from aiortc import RTCPeerConnection, RTCSessionDescription, RTCConfiguration

    class MissingAudioDevice:
        def InputStream(self, **_kwargs):
            raise OSError("no physical audio device")

    monkeypatch.setitem(sys.modules, "sounddevice", MissingAudioDevice())

    class FakeWebSocket:
        def __init__(self): self.messages = []
        async def send(self, value): self.messages.append(value)

    async def scenario():
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        viewer.addTransceiver("audio", direction="sendrecv")
        websocket = FakeWebSocket()
        host = AudioSession(websocket, ice_servers=[])
        try:
            await host.create_offer()
            offer = json.loads(websocket.messages[-1])
            assert offer["type"] == "audio_call_offer"
            assert offer["initiator"] == "host"
            await viewer.setRemoteDescription(RTCSessionDescription(**offer["sdp"]))
            answer = await viewer.createAnswer()
            await viewer.setLocalDescription(answer)
            await host.accept_answer({"sdp": viewer.localDescription.sdp})
            assert host.pc.signalingState == "stable"
        finally:
            await host.close()
            await viewer.close()

    asyncio.run(scenario())


def test_host_audio_offer_answer_negotiation_works_without_sound_hardware(stub_host_ice_addresses):
    from aiortc import RTCPeerConnection, RTCConfiguration

    class FakeWebSocket:
        def __init__(self):
            self.messages = []
        async def send(self, value):
            self.messages.append(value)

    async def scenario():
        from aiortc import RTCSessionDescription
        viewer = RTCPeerConnection(RTCConfiguration(iceServers=[]))
        viewer.addTransceiver("audio", direction="recvonly")
        offer = await viewer.createOffer()
        await viewer.setLocalDescription(offer)
        websocket = FakeWebSocket()
        host = AudioSession(websocket, ice_servers=[])
        try:
            await host.accept_offer({"type": "offer", "sdp": viewer.localDescription.sdp})
            assert len(websocket.messages) == 1
            import json
            answer = json.loads(websocket.messages[0])
            assert answer["type"] == "audio_call_answer"
            assert answer["sdp"]["type"] == "answer"
            assert "m=audio" in answer["sdp"]["sdp"]
            await viewer.setRemoteDescription(RTCSessionDescription(**answer["sdp"]))
            assert viewer.signalingState == "stable"
        finally:
            await host.close()
            await viewer.close()

    asyncio.run(scenario())


def test_audio_device_resolver_prefers_os_defaults_and_falls_back_by_direction():
    class FakeSoundDevice:
        default = types.SimpleNamespace(device=(0, 0))
        def query_devices(self):
            return [
                {"name": "Microsoft Sound Mapper", "max_input_channels": 1, "max_output_channels": 2},
                {"name": "Realtek Microphone", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "Realtek Speakers", "max_input_channels": 0, "max_output_channels": 2},
            ]
    fake = FakeSoundDevice()
    assert resolve_audio_device(fake, 1, "input") == 0
    assert resolve_audio_device(fake, 4, "output") == 0
    assert resolve_audio_device(fake, 4, "input") == 0


def test_audio_device_resolver_uses_default_when_realtek_is_not_available():
    class FakeSoundDevice:
        default = types.SimpleNamespace(device=(0, 1))
        def query_devices(self):
            return [
                {"name": "USB Microphone", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "USB Headphones", "max_input_channels": 0, "max_output_channels": 2},
            ]
    fake = FakeSoundDevice()
    assert resolve_audio_device(fake, 7, "input") == 0
    assert resolve_audio_device(fake, 7, "output") == 1

def test_audio_device_resolver_prefers_system_default_over_stale_numeric_index():
    class FakeSoundDevice:
        default = types.SimpleNamespace(device=(0, 2))
        def query_devices(self):
            return [
                {"name": "USB Microphone", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "Old Microphone", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "USB Headphones", "max_input_channels": 0, "max_output_channels": 2},
                {"name": "Old Speakers", "max_input_channels": 0, "max_output_channels": 2},
            ]
    fake = FakeSoundDevice()
    assert resolve_audio_device(fake, 1, "input") == 0
    assert resolve_audio_device(fake, 3, "output") == 2



def test_microphone_retries_other_endpoints_when_default_driver_fails():
    class FakeStream:
        def __init__(self, device): self.device = device
        def start(self): pass
        def stop(self): pass
        def close(self): pass
    class FakeSoundDevice:
        default = types.SimpleNamespace(device=(0, 0))
        def __init__(self): self.attempts = []
        def query_devices(self):
            return [
                {"name": "Disconnected Bluetooth", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "USB Microphone", "max_input_channels": 1, "max_output_channels": 0},
            ]
        def InputStream(self, **kwargs):
            self.attempts.append(kwargs["device"])
            if kwargs["device"] == 0:
                raise OSError("endpoint disconnected")
            return FakeStream(kwargs["device"])
    fake = FakeSoundDevice()
    track = HostMicrophoneTrack(sounddevice_module=fake)
    try:
        assert fake.attempts == [0, 1]
        assert track._stream is not None
    finally:
        track.stop()


def test_host_playback_retries_available_output_device():
    import numpy as np
    class FakeOutput:
        def __init__(self, **kwargs): self.kwargs = kwargs; self.written = None
        def start(self): pass
        def write(self, samples): self.written = samples
        def stop(self): pass
        def close(self): pass
    class FakeSoundDevice:
        def __init__(self): self.attempts = []; self.output = None
        def query_devices(self, index=None):
            devices = [
                {"name": "Disconnected headset", "max_input_channels": 0, "max_output_channels": 2},
                {"name": "USB speaker", "max_input_channels": 0, "max_output_channels": 1},
            ]
            return devices if index is None else devices[index]
        def OutputStream(self, **kwargs):
            self.attempts.append(kwargs["device"])
            if kwargs["device"] == 0: raise OSError("headset disconnected")
            self.output = FakeOutput(**kwargs)
            return self.output
    fake = FakeSoundDevice()
    session = AudioSession(websocket=None)
    session._sounddevice = fake
    session._output_device_candidates = [0, 1]
    session._output_device = 0
    session._write_output(np.zeros((960, 2), dtype=np.float32))
    assert fake.attempts == [0, 1]
    assert fake.output.kwargs["channels"] == 1
    assert fake.output.written.shape == (960, 1)
    session._close_output()


def test_audio_codec_preferences_keep_opus_and_g711_fallbacks():
    from aiortc import RTCPeerConnection
    from agent.audio_session import configure_audio_codec_preferences

    async def scenario():
        pc = RTCPeerConnection()
        try:
            pc.addTransceiver("audio", direction="sendrecv")
            selected = configure_audio_codec_preferences(pc)
            names = [name.lower() for name in selected]
            assert "audio/opus" in names
            assert "audio/pcmu" in names
            assert "audio/pcma" in names
            assert names.index("audio/opus") < names.index("audio/pcmu") < names.index("audio/pcma")
        finally:
            await pc.close()
    asyncio.run(scenario())


def test_audio_input_candidates_exclude_stereo_mix_and_loopback_by_default():
    class FakeSoundDevice:
        default = type("Default", (), {"device": (0, 2)})()
        def query_devices(self):
            return [
                {"name": "Stereo Mix (Realtek)", "max_input_channels": 2},
                {"name": "Realtek Microphone", "max_input_channels": 1},
                {"name": "Virtual Loopback", "max_input_channels": 2},
            ]
    assert audio_device_candidates(FakeSoundDevice(), "input") == [1]


def test_host_audio_processor_cancels_render_reference_echo():
    import numpy as np
    processor = HostAudioProcessor(echo_delay_ms=100, enable_aec=True)
    samples = 960
    time_axis = np.arange(samples, dtype=np.float32) / 48000
    render = (0.2 * np.sin(2 * np.pi * 700 * time_axis)).astype(np.float32)
    delay = np.zeros(4800, dtype=np.float32)
    residual_levels = []
    for _ in range(30):
        processor.push_render_reference(render)
        processor.push_render_reference(delay)
        residual = processor.process_capture(render * 0.4)
        residual_levels.append(float(np.sqrt(np.mean(residual * residual))))
    assert residual_levels[-1] < residual_levels[0] * 0.05

def test_echo_processor_bounds_oversized_render_reference():
    import numpy as np
    processor = HostAudioProcessor()
    oversized = np.ones(processor._render.size + 1024, dtype=np.float32)
    processor.push_render_reference(oversized)
    assert processor._render_total == processor._render.size
    assert np.all(processor._render == 1.0)


def test_echo_processor_sanitizes_non_finite_capture_samples():
    import numpy as np
    processor = HostAudioProcessor()
    cleaned = processor.process_capture(np.array([0.1, np.nan, np.inf, -np.inf] * 240, dtype=np.float32))
    assert cleaned.shape == (960,)
    assert np.isfinite(cleaned).all()

def test_host_microphone_processing_is_transparent_by_default():
    import numpy as np
    processor = HostAudioProcessor()
    source = (0.08 * np.sin(2 * np.pi * 713 * np.arange(960) / 48000)).astype(np.float32)
    processed = processor.process_capture(source)
    assert float(np.max(np.abs(processed - source))) < 1e-7
    assert processor._enable_aec is False
