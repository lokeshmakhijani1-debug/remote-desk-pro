"""Headless-safe unit and integration coverage for the host WebRTC audio bridge."""
import asyncio
import sys
import types

from agent.audio_session import AudioSession, HostMicrophoneTrack, resolve_audio_device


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


def test_microphone_selects_the_expected_windows_input_device():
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
    assert fake.kwargs["device"] == 1
    assert fake.kwargs["samplerate"] == 48000
    assert fake.kwargs["channels"] == 1
    track.stop()


def test_host_playback_selects_windows_speaker_device_and_stereo_48khz():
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
    assert fake.output.kwargs["device"] == 4
    assert fake.output.kwargs["samplerate"] == 48000
    assert fake.output.kwargs["channels"] == 2
    assert fake.output.written.shape == (960, 2)
    session._close_output()


def test_host_microphone_mute_is_independent_of_viewer_audio_state():
    session = AudioSession(websocket=None)
    class Track:
        enabled = True
    session.microphone = Track()
    session.set_muted(True)
    assert session.microphone.enabled is False
    session.set_muted(False)
    assert session.microphone.enabled is True


def test_host_can_initiate_audio_offer_and_accept_browser_answer_without_hardware(monkeypatch):
    import json
    from aiortc import RTCPeerConnection, RTCSessionDescription

    class MissingAudioDevice:
        def InputStream(self, **_kwargs):
            raise OSError("no physical audio device")

    monkeypatch.setitem(sys.modules, "sounddevice", MissingAudioDevice())

    class FakeWebSocket:
        def __init__(self): self.messages = []
        async def send(self, value): self.messages.append(value)

    async def scenario():
        viewer = RTCPeerConnection()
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


def test_host_audio_offer_answer_negotiation_works_without_sound_hardware():
    from aiortc import RTCPeerConnection

    class FakeWebSocket:
        def __init__(self):
            self.messages = []
        async def send(self, value):
            self.messages.append(value)

    async def scenario():
        from aiortc import RTCSessionDescription
        viewer = RTCPeerConnection()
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


def test_audio_device_resolver_keeps_realtek_defaults_and_falls_back_by_direction():
    class FakeSoundDevice:
        default = types.SimpleNamespace(device=(0, 0))
        def query_devices(self):
            return [
                {"name": "Microsoft Sound Mapper", "max_input_channels": 1, "max_output_channels": 2},
                {"name": "Realtek Microphone", "max_input_channels": 1, "max_output_channels": 0},
                {"name": "Realtek Speakers", "max_input_channels": 0, "max_output_channels": 2},
            ]
    fake = FakeSoundDevice()
    assert resolve_audio_device(fake, 1, "input") == 1
    assert resolve_audio_device(fake, 4, "output") == 2
    assert resolve_audio_device(fake, 4, "input") == 1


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

