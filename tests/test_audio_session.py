"""Headless-safe unit and integration coverage for the host WebRTC audio bridge."""
import asyncio
import sys
import types

from agent.audio_session import AudioSession, HostMicrophoneTrack


def test_microphone_falls_back_to_silence_without_an_audio_device(monkeypatch):
    class MissingDevice:
        def RawInputStream(self, **_kwargs):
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


def test_host_microphone_mute_is_independent_of_viewer_audio_state():
    session = AudioSession(websocket=None)
    class Track:
        enabled = True
    session.microphone = Track()
    session.set_muted(True)
    assert session.microphone.enabled is False
    session.set_muted(False)
    assert session.microphone.enabled is True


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
