"""Best-effort host audio bridge for WebRTC voice calls.

Audio is deliberately isolated from the screen-sharing task. Missing devices,
driver failures, and playback errors degrade to silence/discard rather than
raising into the host relay loop.
"""
from __future__ import annotations

import asyncio
import logging
import queue
import socket
import sys
import threading
import time
from fractions import Fraction
from typing import Any

log = logging.getLogger("remote-desk-agent.audio")

DEFAULT_AUDIO_ICE_SERVERS = ("stun:stun.l.google.com:19302",)
DEFAULT_INPUT_DEVICE = None
DEFAULT_OUTPUT_DEVICE = None
AUDIO_SAMPLE_RATE = 48000
AUDIO_FRAME_SAMPLES = 960
AUDIO_OUTPUT_CHANNELS = 2
OPUS_MAX_AVERAGE_BITRATE = 28000


def audio_device_candidates(sounddevice_module: Any, direction: str, preferred_index=None):
    """Return the OS default and all compatible endpoints in preference order."""
    channel_key = "max_input_channels" if direction == "input" else "max_output_channels"
    try:
        devices = sounddevice_module.query_devices()
        if isinstance(devices, dict):
            devices = [devices]
        devices = list(devices)
    except Exception:
        devices = []
    def usable(index):
        if not (isinstance(index, int) and not isinstance(index, bool)
                and 0 <= index < len(devices)
                and int(devices[index].get(channel_key, 0) or 0) > 0):
            return False
        if direction == "input":
            name = str(devices[index].get("name", "")).casefold()
            if any(marker in name for marker in ("stereo mix", "loopback", "what u hear",
                                                  "wave out mix", "monitor of")):
                return False
        return True
    ordered = []
    try:
        defaults = sounddevice_module.default.device
        default_index = defaults[0 if direction == "input" else 1]
        if usable(default_index):
            ordered.append(int(default_index))
    except Exception:
        pass
    if usable(preferred_index) and preferred_index not in ordered:
        ordered.append(int(preferred_index))
    ordered.extend(i for i in range(len(devices)) if usable(i) and i not in ordered)
    return ordered or ([None] if direction != "input" or not devices else [])


def resolve_audio_device(sounddevice_module: Any, preferred_index=None, direction: str = "input"):
    """Resolve the OS default, then any compatible endpoint; never assume an index."""
    return audio_device_candidates(sounddevice_module, direction, preferred_index)[0]


def configure_audio_codec_preferences(peer_connection):
    """Prefer Opus while retaining interoperable PCMU/PCMA fallbacks."""
    try:
        from aiortc import RTCRtpSender
        codecs = list(RTCRtpSender.getCapabilities("audio").codecs)
        priority = {"audio/opus": 0, "audio/pcmu": 1, "audio/pcma": 2}
        codecs.sort(key=lambda codec: priority.get(str(codec.mimeType).lower(), 3))
        for transceiver in peer_connection.getTransceivers():
            if getattr(transceiver, "kind", None) == "audio":
                transceiver.setCodecPreferences(codecs)
        return [str(codec.mimeType) for codec in codecs]
    except Exception:
        log.debug("Audio codec preference API unavailable; using WebRTC defaults", exc_info=True)
        return []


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


# ifaddr 0.2.0's Windows ctypes adapter walk can raise a process-level
# access violation during concurrent ICE gathering. Avoid that native path.
_WINDOWS_ICE_ENUMERATION_LOCK = threading.RLock()


def _safe_windows_host_addresses(use_ipv4: bool = True, use_ipv6: bool = False) -> list[str]:
    if sys.platform != "win32":
        return []
    addresses: list[str] = []
    with _WINDOWS_ICE_ENUMERATION_LOCK:
        if use_ipv4:
            try:
                # UDP connect selects a local interface without sending packets.
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                try:
                    probe.connect(("192.0.2.1", 9))
                    local_ip = probe.getsockname()[0]
                    if local_ip and local_ip != "0.0.0.0":
                        addresses.append(local_ip)
                finally:
                    probe.close()
            except OSError:
                pass
            if not addresses:
                addresses.append("127.0.0.1")
        if use_ipv6:
            try:
                probe6 = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
                try:
                    probe6.connect(("2001:db8::1", 9))
                    local_ip6 = probe6.getsockname()[0]
                    if local_ip6 and local_ip6 != "::":
                        addresses.append(local_ip6)
                finally:
                    probe6.close()
            except OSError:
                pass
            if not addresses and not use_ipv4:
                addresses.append("::1")
    return addresses


def _install_windows_ice_address_guard() -> None:
    if sys.platform != "win32":
        return
    try:
        import ifaddr
        import aioice.ice
    except ImportError:
        return

    original_get_adapters = ifaddr.get_adapters

    def safe_get_adapters(*args, **kwargs):
        # Serialize and fail closed if the ctypes-backed adapter call raises;
        # aioice itself uses the socket-based resolver below.
        with _WINDOWS_ICE_ENUMERATION_LOCK:
            try:
                return original_get_adapters(*args, **kwargs)
            except Exception:
                log.warning("Windows adapter enumeration failed; using socket ICE fallback", exc_info=True)
                return []

    def safe_get_host_addresses(use_ipv4: bool = True, use_ipv6: bool = False) -> list[str]:
        return _safe_windows_host_addresses(use_ipv4=use_ipv4, use_ipv6=use_ipv6)

    if not getattr(ifaddr.get_adapters, "_remote_desk_safe", False):
        safe_get_adapters._remote_desk_safe = True
        ifaddr.get_adapters = safe_get_adapters
    if not getattr(aioice.ice.get_host_addresses, "_remote_desk_safe", False):
        safe_get_host_addresses._remote_desk_safe = True
        aioice.ice.get_host_addresses = safe_get_host_addresses


_install_windows_ice_address_guard()


class HostAudioProcessor:
    """Safe microphone pass-through; optional experimental NLMS AEC."""
    def __init__(self, sample_rate=AUDIO_SAMPLE_RATE, frame_samples=AUDIO_FRAME_SAMPLES,
                 echo_delay_ms=100, filter_taps=96, enable_aec=False):
        import numpy as np
        self._np = np
        self._sample_rate = int(sample_rate)
        self._enable_aec = bool(enable_aec)
        self._delay_samples = max(0, int(self._sample_rate * echo_delay_ms / 1000))
        self._render = np.zeros(self._sample_rate * 2, dtype=np.float32)
        self._render_pos = 0
        self._render_total = 0
        self._lock = threading.Lock()
        self._weights = np.zeros(filter_taps, dtype=np.float32)
        self._history = np.zeros(filter_taps, dtype=np.float32)
        self._mu = 0.12
        self._noise_floor = np.full(frame_samples // 2 + 1, 0.002, dtype=np.float32)
        self._agc_gain = 1.0

    def push_render_reference(self, samples):
        np = self._np
        mono = np.asarray(samples, dtype=np.float32)
        if mono.ndim > 1:
            mono = np.mean(mono, axis=1)
        mono = np.clip(mono.reshape(-1), -1.0, 1.0)
        # Bound large callback writes before touching the AEC ring buffer.
        if mono.size > self._render.size:
            mono = mono[-self._render.size:]
        if not mono.size:
            return
        with self._lock:
            size = len(self._render)
            first = min(len(mono), size - self._render_pos)
            self._render[self._render_pos:self._render_pos + first] = mono[:first]
            remaining = len(mono) - first
            if remaining:
                self._render[:remaining] = mono[first:]
            self._render_pos = (self._render_pos + len(mono)) % size
            self._render_total += len(mono)

    def _reference_frame(self, count):
        np = self._np
        with self._lock:
            if self._render_total < self._delay_samples + count:
                return np.zeros(count, dtype=np.float32)
            end = (self._render_pos - self._delay_samples) % len(self._render)
            start = (end - count) % len(self._render)
            indexes = (start + np.arange(count)) % len(self._render)
            return self._render[indexes].copy()

    def process_capture(self, samples):
        np = self._np
        captured = np.asarray(samples, dtype=np.float32).reshape(-1)
        if not captured.size:
            return captured
        if not np.isfinite(captured).all():
            captured = np.nan_to_num(captured, nan=0.0, posinf=0.0, neginf=0.0)
        # Keep the host microphone transparent by default. Frame-wise spectral
        # gating and fast AGC can create metallic/warbling artifacts on speech.
        # Enable the experimental AEC only after calibrating the render delay.
        if not self._enable_aec:
            return np.clip(captured, -1.0, 1.0).astype(np.float32, copy=False)
        reference = self._reference_frame(len(captured))
        residual = np.empty_like(captured)
        ref_rms = float(np.sqrt(np.mean(reference * reference) + 1e-12))
        mic_rms = float(np.sqrt(np.mean(captured * captured) + 1e-12))
        adapt = ref_rms > 0.002 and mic_rms < max(0.35, ref_rms * 5.0)
        for index, sample in enumerate(captured):
            self._history[1:] = self._history[:-1]
            self._history[0] = reference[index]
            estimate = float(np.dot(self._weights, self._history))
            error = float(sample) - estimate
            residual[index] = error
            if adapt:
                norm = float(np.dot(self._history, self._history)) + 1e-5
                self._weights *= 0.999995
                self._weights += (self._mu * error / norm) * self._history
        spectrum = np.fft.rfft(residual)
        magnitude = np.abs(spectrum)
        frame_rms = float(np.sqrt(np.mean(residual * residual) + 1e-12))
        if frame_rms < 0.035:
            self._noise_floor = 0.96 * self._noise_floor + 0.04 * magnitude
        gain = np.clip(1.0 - (1.35 * self._noise_floor) / (magnitude + 1e-6), 0.12, 1.0)
        cleaned = np.fft.irfft(spectrum * gain, n=len(residual)).astype(np.float32)
        level = float(np.sqrt(np.mean(cleaned * cleaned) + 1e-9))
        target_gain = float(np.clip(0.12 / max(level, 0.008), 0.5, 4.0))
        smoothing = 0.25 if target_gain < self._agc_gain else 0.06
        self._agc_gain += smoothing * (target_gain - self._agc_gain)
        return np.clip(cleaned * self._agc_gain, -1.0, 1.0).astype(np.float32)


class HostMicrophoneTrack(MediaStreamTrack):
    """48 kHz mono microphone track; emits silence when no device is available."""

    kind = "audio"

    def __init__(self, sounddevice_module: Any = None, device=None, audio_processor=None):
        if MediaStreamTrack is not object:
            super().__init__()
        self.enabled = True
        self._sounddevice = sounddevice_module
        self._audio_processor = audio_processor
        self._frames: queue.Queue[bytes] = queue.Queue(maxsize=12)
        self._stream = None
        self._pts = 0
        self._closed = False
        self._silence = b"\x00\x00" * 960
        try:
            if self._sounddevice is None:
                import sounddevice as sd
                self._sounddevice = sd
            last_error = None
            for selected_device in audio_device_candidates(self._sounddevice, "input", device):
                stream = None
                try:
                    stream = self._sounddevice.InputStream(
                        device=selected_device, samplerate=AUDIO_SAMPLE_RATE,
                        channels=1, dtype="float32", blocksize=AUDIO_FRAME_SAMPLES,
                        latency="high", callback=self._capture_callback,
                    )
                    stream.start()
                    self._stream = stream
                    log.info("Host microphone capture started (device=%s).", selected_device)
                    break
                except Exception as exc:
                    last_error = exc
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                    log.info("Microphone endpoint %s unavailable; trying fallback: %s", selected_device, exc)
            if self._stream is None:
                log.warning("No usable microphone endpoint; sending silence: %s", last_error or "none enumerated")
        except Exception as exc:
            self._stream = None
            log.warning("Microphone discovery unavailable; sending silence: %s", exc)

    def _capture_callback(self, indata, frames, timing, status):
        if status:
            log.debug("Microphone callback status: %s", status)
        try:
            import numpy as np
            captured = np.asarray(indata, dtype=np.float32).reshape(-1)
            if self._audio_processor is not None:
                captured = self._audio_processor.process_capture(captured)
            pcm = (np.clip(captured, -1.0, 1.0) * 32767.0).astype(np.int16).tobytes()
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
        self._output_lock = threading.RLock()
        self._output_refresh_at = 0.0
        self._sounddevice = None
        self._closing = False
        self._muted = False
        self._input_device = None
        self._output_device = None
        self._output_device_candidates = [None]
        try:
            self._audio_processor = HostAudioProcessor()
        except Exception as exc:
            self._audio_processor = None
            log.warning('Host audio processing unavailable; echo cancellation is disabled: %s', exc)

    def _prepare_audio_devices(self):
        if self._sounddevice is None:
            import sounddevice as sd
            self._sounddevice = sd
        self._input_device = resolve_audio_device(self._sounddevice, direction="input")
        self._output_device_candidates = audio_device_candidates(self._sounddevice, "output")
        self._output_device = self._output_device_candidates[0]
        log.info("Host audio devices selected input=%s output=%s (loopback inputs excluded)",
                 self._input_device, self._output_device)

    async def accept_offer(self, sdp: dict):
        if RTCPeerConnection is None:
            raise RuntimeError("WebRTC audio dependencies are unavailable") from _AIORTC_IMPORT_ERROR
        await self.close()
        try:
            self._prepare_audio_devices()
        except Exception as exc:
            log.warning("Audio device discovery unavailable; continuing with best-effort defaults: %s", exc)
        self.pc = RTCPeerConnection(build_audio_rtc_configuration(self.ice_servers))
        self.microphone = HostMicrophoneTrack(self._sounddevice, self._input_device, self._audio_processor)
        self.microphone.enabled = not self._muted
        self.pc.addTrack(self.microphone)
        configure_audio_codec_preferences(self.pc)

        @self.pc.on("connectionstatechange")
        async def on_connection_state_change():
            log.info("Host audio peer connection state=%s", self.pc.connectionState if self.pc else "closed")

        @self.pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                task = asyncio.create_task(self._play_remote_audio(track))
                self._playback_tasks.add(task)
                task.add_done_callback(self._playback_tasks.discard)

        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=str(sdp.get("sdp", "")), type="offer")
        )
        for candidate in self._pending_candidates:
            await self._apply_candidate(candidate)
        self._pending_candidates.clear()
        answer = await self.pc.createAnswer()
        await self.pc.setLocalDescription(answer)
        await self.websocket.send(__import__("json").dumps({
            "type": "audio_call_answer",
            "sdp": {"type": self.pc.localDescription.type, "sdp": limit_opus_sdp_bitrate(self.pc.localDescription.sdp)},
        }))

    async def create_offer(self):
        """Start a host-initiated call and signal its offer to the connected viewer."""
        if RTCPeerConnection is None:
            raise RuntimeError("WebRTC audio dependencies are unavailable") from _AIORTC_IMPORT_ERROR
        await self.close()
        try:
            self._prepare_audio_devices()
        except Exception as exc:
            log.warning("Audio device discovery unavailable; continuing with best-effort defaults: %s", exc)
        self.pc = RTCPeerConnection(build_audio_rtc_configuration(self.ice_servers))
        self.microphone = HostMicrophoneTrack(self._sounddevice, self._input_device, self._audio_processor)
        self.microphone.enabled = not self._muted
        self.pc.addTrack(self.microphone)
        configure_audio_codec_preferences(self.pc)

        @self.pc.on("connectionstatechange")
        async def on_connection_state_change():
            log.info("Host audio peer connection state=%s", self.pc.connectionState if self.pc else "closed")

        @self.pc.on("track")
        def on_track(track):
            if track.kind == "audio":
                task = asyncio.create_task(self._play_remote_audio(track))
                self._playback_tasks.add(task)
                task.add_done_callback(self._playback_tasks.discard)

        offer = await self.pc.createOffer()
        await self.pc.setLocalDescription(offer)
        await self.websocket.send(__import__("json").dumps({
            "type": "audio_call_offer",
            "sdp": {"type": self.pc.localDescription.type, "sdp": limit_opus_sdp_bitrate(self.pc.localDescription.sdp)},
            "initiator": "host",
        }))

    async def accept_answer(self, sdp: dict):
        if self.pc is None:
            raise RuntimeError("No outgoing host audio call is pending")
        await self.pc.setRemoteDescription(
            RTCSessionDescription(sdp=str(sdp.get("sdp", "")), type="answer")
        )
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

    def set_muted(self, muted: bool):
        self._muted = bool(muted)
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
            log.warning("Host playback unavailable; remote audio will be discarded: %s", exc)
            self._sounddevice = None
            self._close_output()
            return
        try:
            while True:
                try:
                    frame = await track.recv()
                    for output_frame in resampler.resample(frame):
                        samples = output_frame.to_ndarray().reshape(-1, AUDIO_OUTPUT_CHANNELS)
                        if self._audio_processor is not None:
                            self._audio_processor.push_render_reference(samples)
                        await asyncio.to_thread(self._write_output, samples)
                except asyncio.CancelledError:
                    log.info("Remote audio playback task cancelled; releasing output stream.")
                    raise
                except Exception as exc:
                    log.info("Remote audio track ended or playback failed: %s", exc)
                    break
        finally:
            await asyncio.to_thread(self._close_output)

    def _refresh_output_device_candidates(self):
        now = time.monotonic()
        if now - self._output_refresh_at < 1.5 or self._sounddevice is None:
            return
        self._output_refresh_at = now
        try:
            defaults = self._sounddevice.default.device
            default_output = defaults[1] if isinstance(defaults, (tuple, list)) and len(defaults) > 1 else None
            refreshed = audio_device_candidates(self._sounddevice, "output", default_output)
            self._output_device_candidates = refreshed or [None]
            if default_output is not None and default_output in self._output_device_candidates:
                self._output_device = default_output
        except Exception:
            log.debug("Could not refresh default output device; retaining previous candidates", exc_info=True)

    def _write_output(self, samples):
        with self._output_lock:
            return self._write_output_locked(samples)

    def _write_output_locked(self, samples):
        import numpy as np
        self._refresh_output_device_candidates()
        candidates = list(self._output_device_candidates or [self._output_device, None])
        if self._output_device is not None and self._output_device not in candidates:
            candidates.insert(0, self._output_device)
        last_error = None
        for device_index in candidates:
            try:
                if self._output is None or getattr(self, "_active_output_device", None) != device_index:
                    self._close_output()
                    info = None
                    try:
                        info = self._sounddevice.query_devices(device_index) if device_index is not None else None
                    except Exception:
                        pass
                    max_channels = int((info or {}).get("max_output_channels", 2) or 2)
                    channels = 2 if max_channels >= 2 else 1
                    output = self._sounddevice.OutputStream(
                        device=device_index, samplerate=AUDIO_SAMPLE_RATE,
                        channels=channels, dtype="float32", blocksize=AUDIO_FRAME_SAMPLES,
                        latency="high",
                    )
                    output.start()
                    self._output = output
                    self._active_output_device = device_index
                    self._active_output_channels = channels
                    self._output_device = device_index
                payload = samples if self._active_output_channels == 2 else np.mean(samples, axis=1, keepdims=True)
                self._output.write(payload)
                return
            except Exception as exc:
                last_error = exc
                log.info("Speaker endpoint %s unavailable; trying fallback: %s", device_index, exc)
                self._close_output()
        log.warning("No usable speaker endpoint; incoming audio is being discarded: %s", last_error)

    def _close_output(self):
        with self._output_lock:
            return self._close_output_locked()

    def _close_output_locked(self):
        output, self._output = self._output, None
        if output is not None:
            try:
                output.stop()
            except Exception:
                log.debug("Audio output stop failed", exc_info=True)
            try:
                output.close()
            except Exception:
                log.debug("Audio output close failed", exc_info=True)
        self._active_output_device = None

    async def close(self, *, cancelled: bool = False):
        if self._closing:
            return
        self._closing = True
        interrupted = False
        tasks = tuple(self._playback_tasks)
        for task in tasks:
            if not task.done():
                task.cancel()
        try:
            if tasks:
                try:
                    await asyncio.gather(*tasks, return_exceptions=True)
                except asyncio.CancelledError:
                    interrupted = True
            self._playback_tasks.clear()
            if self.microphone is not None:
                try:
                    self.microphone.stop()
                except Exception:
                    log.warning("Microphone track cleanup failed", exc_info=True)
                self.microphone = None
            pc, self.pc = self.pc, None
            if pc is not None:
                close_task = asyncio.create_task(pc.close())
                try:
                    await asyncio.shield(close_task)
                except asyncio.CancelledError:
                    interrupted = True
                    try:
                        await asyncio.shield(close_task)
                    except Exception:
                        log.debug("WebRTC peer close failed during cancellation", exc_info=True)
                except Exception:
                    log.debug("WebRTC peer close failed", exc_info=True)
            self._close_output()
            self._pending_candidates.clear()
            if cancelled or interrupted:
                log.info("Audio session cleanup completed (cancelled=%s interrupted=%s).", cancelled, interrupted)
        finally:
            self._closing = False
        if interrupted:
            raise asyncio.CancelledError()
