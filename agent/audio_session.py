"""Best-effort host audio bridge for WebRTC voice calls.

Audio is deliberately isolated from the screen-sharing task. Missing devices,
driver failures, and playback errors degrade to silence/discard rather than
raising into the host relay loop.
"""
from __future__ import annotations

import asyncio
import logging
import queue
from fractions import Fraction
from typing import Any

log = logging.getLogger("remote-desk-agent.audio")

DEFAULT_AUDIO_ICE_SERVERS = ("stun:stun.l.google.com:19302",)
DEFAULT_INPUT_DEVICE = 1
DEFAULT_OUTPUT_DEVICE = 4
AUDIO_SAMPLE_RATE = 48000
AUDIO_FRAME_SAMPLES = 960
AUDIO_OUTPUT_CHANNELS = 2
OPUS_MAX_AVERAGE_BITRATE = 28000


def resolve_audio_device(sounddevice_module: Any, preferred_index: int, direction: str):
    """Keep the configured Realtek device when valid; otherwise find a usable endpoint."""
    channel_key = "max_input_channels" if direction == "input" else "max_output_channels"
    try:
        devices = sounddevice_module.query_devices()
        if isinstance(devices, dict):
            devices = [devices]
        devices = list(devices)
    except Exception:
        log.warning("Audio device enumeration failed; preserving preferred %s device=%s", direction, preferred_index, exc_info=True)
        return preferred_index
    def usable(index):
        return (isinstance(index, int) and 0 <= index < len(devices)
                and int(devices[index].get(channel_key, 0) or 0) > 0)
    if usable(preferred_index):
        return preferred_index
    for index, device in enumerate(devices):
        if usable(index) and "realtek" in str(device.get("name", "")).casefold():
            return index
    try:
        defaults = sounddevice_module.default.device
        default_index = defaults[0 if direction == "input" else 1]
        if usable(default_index):
            return int(default_index)
    except Exception:
        pass
    return next((index for index in range(len(devices)) if usable(index)), None)


def build_audio_rtc_configuration(ice_servers=None):
    """Build aiortc ICE configuration with public STUN fallback."""
    if RTCConfiguration is None or RTCIceServer is None:
        raise RuntimeError("aiortc ICE configuration is unavailable") from _AIORTC_IMPORT_ERROR
    urls = DEFAULT_AUDIO_ICE_SERVERS if ice_servers is None else ice_servers
    servers = []
    for server in urls:
        if isinstance(server, str):
            servers.append(RTCIceServer(urls=server))
        elif isinstance(server, dict) and isinstance(server.get("urls"), (str, list, tuple)):
            servers.append(RTCIceServer(
                urls=server["urls"],
                username=server.get("username"),
                credential=server.get("credential"),
            ))
        else:
            servers.append(server)
    return RTCConfiguration(iceServers=servers)


def limit_opus_sdp_bitrate(sdp: str, bitrate: int = OPUS_MAX_AVERAGE_BITRATE) -> str:
    """Advertise a conservative Opus average-bitrate cap in negotiated SDP."""
    lines = sdp.splitlines()
    opus_payloads = set()
    for line in lines:
        if line.startswith("a=rtpmap:") and " opus/" in line.lower():
            opus_payloads.add(line.split(":", 1)[1].split()[0])
    if not opus_payloads:
        return sdp
    for payload in opus_payloads:
        index = next((i for i, line in enumerate(lines) if line.startswith(f"a=fmtp:{payload} ")), None)
        if index is None:
            lines.append(f"a=fmtp:{payload} maxaveragebitrate={int(bitrate)};useinbandfec=1;stereo=0")
            continue
        params = [part.strip() for part in lines[index].split(" ", 1)[1].split(";") if part.strip()]
        params = [part for part in params if not part.lower().startswith("maxaveragebitrate=")]
        params.append(f"maxaveragebitrate={int(bitrate)}")
        if not any(part.lower().startswith("useinbandfec=") for part in params):
            params.append("useinbandfec=1")
        lines[index] = f"a=fmtp:{payload} " + ";".join(params)
    return "\r\n".join(lines) + ("\r\n" if sdp.endswith(("\n", "\r")) else "")


try:
    from aiortc import MediaStreamTrack, RTCPeerConnection, RTCSessionDescription, RTCConfiguration, RTCIceServer
    from aiortc.sdp import candidate_from_sdp
    from av import AudioFrame, AudioResampler
except Exception as exc:  # pragma: no cover - exercised on minimal installs
    MediaStreamTrack = object  # type: ignore[assignment,misc]
    RTCPeerConnection = None
    RTCSessionDescription = None
    RTCConfiguration = None
    RTCIceServer = None
    candidate_from_sdp = None
    AudioFrame = None
    AudioResampler = None
    _AIORTC_IMPORT_ERROR = exc
else:
    _AIORTC_IMPORT_ERROR = None


class HostMicrophoneTrack(MediaStreamTrack):
    """48 kHz mono microphone track; emits silence when no device is available."""

    kind = "audio"

    def __init__(self, sounddevice_module: Any = None, device: int = DEFAULT_INPUT_DEVICE):
        if MediaStreamTrack is not object:
            super().__init__()
        self.enabled = True
        self._sounddevice = sounddevice_module
        self._frames: queue.Queue[bytes] = queue.Queue(maxsize=12)
        self._stream = None
        self._pts = 0
        self._closed = False
        self._silence = b"\x00\x00" * 960
        try:
            if self._sounddevice is None:
                import sounddevice as sd
                self._sounddevice = sd
            selected_device = resolve_audio_device(self._sounddevice, device, "input")
            self._stream = self._sounddevice.InputStream(
                device=selected_device, samplerate=AUDIO_SAMPLE_RATE,
                channels=1, dtype="float32", blocksize=AUDIO_FRAME_SAMPLES,
                latency="low", callback=self._capture_callback,
            )
            self._stream.start()
            log.info("Host microphone capture started.")
        except Exception as exc:
            self._stream = None
            log.exception("Host microphone unavailable; sending silence")

    def _capture_callback(self, indata, frames, timing, status):
        if status:
            log.debug("Microphone callback status: %s", status)
        try:
            import numpy as np
            pcm = (np.clip(np.asarray(indata, dtype=np.float32).reshape(-1), -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
            try:
                self._frames.put_nowait(pcm)
            except queue.Full:
                # Drop the oldest frame to keep microphone latency bounded.
                try:
                    self._frames.get_nowait()
                    self._frames.put_nowait(pcm)
                except (queue.Empty, queue.Full):
                    pass
        except Exception:
            log.debug("Microphone capture callback dropped an invalid frame", exc_info=True)

    async def recv(self):
        if AudioFrame is None:
            raise RuntimeError("PyAV is required for WebRTC audio")
        if not self.enabled or self._stream is None or self._closed:
            payload = self._silence
            await asyncio.sleep(0.02)
        else:
            try:
                payload = await asyncio.to_thread(self._frames.get, True, 0.04)
            except queue.Empty:
                payload = self._silence
        expected_bytes = AUDIO_FRAME_SAMPLES * 2
        payload = payload[:expected_bytes].ljust(expected_bytes, b"\x00")
        frame = AudioFrame(format="s16", layout="mono", samples=AUDIO_FRAME_SAMPLES)
        frame.planes[0].update(payload)
        frame.sample_rate = AUDIO_SAMPLE_RATE
        frame.pts = self._pts
        frame.time_base = Fraction(1, 48000)
        self._pts += AUDIO_FRAME_SAMPLES
        return frame

    def stop(self):
        self._closed = True
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                log.debug("Microphone stream shutdown failed", exc_info=True)
        try:
            super().stop()
        except Exception:
            pass


class AudioSession:
    """One approved viewer/host voice session."""

    def __init__(self, websocket, ice_servers=None):
        self.websocket = websocket
        self.ice_servers = ice_servers
        self.pc = None
        self.microphone = None
        self._pending_candidates = []
        self._playback_tasks = set()
        self._output = None
        self._sounddevice = None
        self._muted = False
        self._input_device = DEFAULT_INPUT_DEVICE
        self._output_device = DEFAULT_OUTPUT_DEVICE

    def _prepare_audio_devices(self):
        if self._sounddevice is None:
            import sounddevice as sd
            self._sounddevice = sd
        self._input_device = resolve_audio_device(self._sounddevice, DEFAULT_INPUT_DEVICE, "input")
        self._output_device = resolve_audio_device(self._sounddevice, DEFAULT_OUTPUT_DEVICE, "output")
        log.info("Audio devices resolved input=%s output=%s", self._input_device, self._output_device)

    async def _send_signal(self, message: dict) -> bool:
        """Send audio signaling without surfacing expected closed-socket races."""
        import json
        try:
            await self.websocket.send(json.dumps(message))
            return True
        except Exception as exc:
            closed = (
                exc.__class__.__name__.startswith("ConnectionClosed")
                or getattr(self.websocket, "closed", False)
                or getattr(getattr(self.websocket, "state", None), "name", "") == "CLOSED"
            )
            if not closed:
                raise
            log.warning("Audio signaling skipped because relay WebSocket is closed: %s", exc)
            return False

    def _attach_peer_diagnostics(self):
        """Log ICE, peer-connection and signaling state transitions."""
        pc = self.pc
        if pc is None:
            return

        @pc.on("iceconnectionstatechange")
        async def on_ice_connection_state_change():
            log.info("WebRTC ICE connection state changed: %s", pc.iceConnectionState)

        @pc.on("connectionstatechange")
        async def on_connection_state_change():
            log.info("WebRTC peer connection state changed: %s", pc.connectionState)

        @pc.on("signalingstatechange")
        async def on_signaling_state_change():
            log.info("WebRTC signaling state changed: %s", pc.signalingState)

        @pc.on("icegatheringstatechange")
        async def on_ice_gathering_state_change():
            log.info("WebRTC ICE gathering state changed: %s", pc.iceGatheringState)

    async def accept_offer(self, sdp: dict):
        if RTCPeerConnection is None:
            raise RuntimeError("WebRTC audio dependencies are unavailable") from _AIORTC_IMPORT_ERROR
        await self.close()
        try:
            await asyncio.to_thread(self._prepare_audio_devices)
        except Exception:
            log.exception("Audio device enumeration unavailable; using configured Windows defaults")
        self.pc = RTCPeerConnection(build_audio_rtc_configuration(self.ice_servers))
        self._attach_peer_diagnostics()
        log.info("WebRTC audio offer accepted; creating host microphone and playback tracks")
        self.microphone = await asyncio.to_thread(
            HostMicrophoneTrack, self._sounddevice, self._input_device
        )
        self.microphone.enabled = not self._muted
        self.pc.addTrack(self.microphone)

        @self.pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                task = asyncio.create_task(self._play_remote_audio(track))
                self._playback_tasks.add(task)
                task.add_done_callback(self._playback_tasks.discard)

        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=str(sdp.get("sdp", "")), type="offer")
        )
        log.info("WebRTC remote offer description applied")
        for candidate in self._pending_candidates:
            await self._apply_candidate(candidate)
        self._pending_candidates.clear()
        answer = await self.pc.createAnswer()
        await self.pc.setLocalDescription(answer)
        await self._send_signal({
            "type": "audio_call_answer",
            "sdp": {"type": self.pc.localDescription.type, "sdp": limit_opus_sdp_bitrate(self.pc.localDescription.sdp)},
        })
        log.info("WebRTC audio answer signaling sent")

    async def create_offer(self):
        """Start a host-initiated call and signal its offer to the connected viewer."""
        if RTCPeerConnection is None:
            raise RuntimeError("WebRTC audio dependencies are unavailable") from _AIORTC_IMPORT_ERROR
        await self.close()
        try:
            await asyncio.to_thread(self._prepare_audio_devices)
        except Exception:
            log.exception("Audio device enumeration unavailable; using configured Windows defaults")
        self.pc = RTCPeerConnection(build_audio_rtc_configuration(self.ice_servers))
        self._attach_peer_diagnostics()
        log.info("WebRTC host-initiated audio offer creating")
        self.microphone = await asyncio.to_thread(
            HostMicrophoneTrack, self._sounddevice, self._input_device
        )
        self.microphone.enabled = not self._muted
        self.pc.addTrack(self.microphone)

        @self.pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                task = asyncio.create_task(self._play_remote_audio(track))
                self._playback_tasks.add(task)
                task.add_done_callback(self._playback_tasks.discard)

        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)
        await self._send_signal({
            "type": "audio_call_offer",
            "sdp": {"type": self.pc.localDescription.type, "sdp": limit_opus_sdp_bitrate(self.pc.localDescription.sdp)},
            "initiator": "host",
        })
        log.info("WebRTC audio offer signaling sent")

    async def accept_answer(self, sdp: dict):
        if self.pc is None:
            raise RuntimeError("No outgoing host audio call is pending")
        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=str(sdp.get("sdp", "")), type="answer")
        )
        log.info("WebRTC remote answer applied")
        for candidate in self._pending_candidates:
            await self._apply_candidate(candidate)
        self._pending_candidates.clear()

    async def add_ice_candidate(self, candidate: dict):
        if not candidate or not candidate.get("candidate"):
            return
        if self.pc is None or self.pc.remoteDescription is None:
            self._pending_candidates.append(candidate)
            return
        await self._apply_candidate(candidate)

    async def _apply_candidate(self, value: dict):
        raw = str(value.get("candidate", ""))
        if raw.startswith("candidate:"):
            raw = raw[len("candidate:"):]
        candidate = candidate_from_sdp(raw)
        candidate.sdpMid = value.get("sdpMid")
        candidate.sdpMLineIndex = value.get("sdpMLineIndex")
        await self.pc.addIceCandidate(candidate)
        log.debug("WebRTC remote ICE candidate applied")

    def set_muted(self, muted: bool):
        self._muted = bool(muted)
        log.info("Host microphone mute state changed muted=%s", self._muted)
        if self.microphone is not None:
            self.microphone.enabled = not self._muted

    async def _play_remote_audio(self, track):
        try:
            if self._sounddevice is None:
                import sounddevice as sd
                self._sounddevice = sd
            if AudioResampler is None:
                raise RuntimeError("PyAV audio resampling is unavailable")
            resampler = AudioResampler(format="flt", layout="stereo", rate=AUDIO_SAMPLE_RATE)
        except Exception as exc:
            log.exception("Host playback unavailable; remote audio will be discarded")
            self._sounddevice = None
            return
        while True:
            try:
                frame = await track.recv()
                for output_frame in resampler.resample(frame):
                    samples = output_frame.to_ndarray().reshape(-1, AUDIO_OUTPUT_CHANNELS)
                    await asyncio.to_thread(self._write_output, samples)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                log.info("Remote audio track ended or playback failed: %s", exc, exc_info=True)
                break

    def _write_output(self, samples):
        try:
            if self._output is None:
                self._output = self._sounddevice.OutputStream(
                    device=self._output_device, samplerate=AUDIO_SAMPLE_RATE,
                    channels=AUDIO_OUTPUT_CHANNELS, dtype="float32", blocksize=AUDIO_FRAME_SAMPLES,
                    latency="low",
                )
                self._output.start()
            self._output.write(samples)
        except Exception as exc:
            log.exception("Host audio output device failed; dropping audio")
            self._close_output()

    def _close_output(self):
        output, self._output = self._output, None
        if output is not None:
            try:
                output.stop()
                output.close()
            except Exception:
                pass

    async def close(self):
        if self.pc is not None:
            log.info("Closing WebRTC audio peer; connection_state=%s ice_state=%s",
                     self.pc.connectionState, self.pc.iceConnectionState)
        for task in tuple(self._playback_tasks):
            task.cancel()
        if self._playback_tasks:
            await asyncio.gather(*self._playback_tasks, return_exceptions=True)
        self._playback_tasks.clear()
        if self.microphone is not None:
            microphone, self.microphone = self.microphone, None
            await asyncio.to_thread(microphone.stop)
        if self.pc is not None:
            try:
                await self.pc.close()
            except Exception:
                log.debug("WebRTC peer close failed", exc_info=True)
            self.pc = None
        self._close_output()
        self._pending_candidates.clear()
