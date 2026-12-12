"""Explicitly consented MP4 session recorder with bounded retention and SHA-256 audit."""
from __future__ import annotations

import hashlib
import base64
import json
import logging
import os
import re
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("remote-desk-agent")
RECORDING_DIR = Path.home() / "Videos" / "RemoteDeskPro-Recordings"


def cleanup_recordings(folder: Path = RECORDING_DIR, keep_last: int = 5, max_storage_mb: int = 1024) -> list[Path]:
    """Remove oldest completed MP4 files until both retention limits are met."""
    root = Path(folder).expanduser().resolve()
    root.mkdir(parents=True, exist_ok=True)
    keep_last = max(1, min(int(keep_last), 100))
    max_bytes = max(100, min(int(max_storage_mb), 20480)) * 1024 * 1024
    files = sorted(
        (p for p in root.glob("session_*.mp4") if p.is_file() and not p.is_symlink()),
        key=lambda p: p.stat().st_mtime,
        reverse=True,
    )
    removed: list[Path] = []
    total = sum(p.stat().st_size for p in files)
    # The list is newest-first; evict from its tail so the newest recordings survive.
    while files and (len(files) > keep_last or total > max_bytes):
        path = files.pop()
        size = path.stat().st_size
        path.unlink()
        path.with_suffix(".events.jsonl").unlink(missing_ok=True)
        total -= size
        removed.append(path)
    return removed


_RECORDING_NAME = re.compile(r"^session_[A-Za-z0-9_.-]+\.mp4$")


def _recording_target(filename: str, folder: Path) -> tuple[Path, Path]:
    if not isinstance(filename, str) or not _RECORDING_NAME.fullmatch(filename):
        raise ValueError("Invalid recording filename")
    root = Path(folder).expanduser().resolve()
    candidate = root / filename
    if candidate.is_symlink():
        raise ValueError("Recording symlinks are not allowed")
    target = candidate.resolve()
    if target.parent != root or target.is_symlink():
        raise ValueError("Recording path escapes the recording folder")
    return root, target


def _sha256_path(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _audit_recording_event(root: Path, event: str, filename: str, **fields) -> None:
    audit_path = root / "audit.jsonl"
    record = {"event": event, "at": datetime.now(timezone.utc).isoformat(),
              "recording": filename, **fields}
    with audit_path.open("a", encoding="utf-8") as stream:
        stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
        stream.flush()
        os.fsync(stream.fileno())


def list_recordings(folder: Path = RECORDING_DIR) -> list[dict]:
    """List completed, regular MP4 recordings without following symlinks."""
    root = Path(folder).expanduser().resolve()
    if not root.exists():
        return []
    completed = None
    audit_path = root / "audit.jsonl"
    if audit_path.is_file() and not audit_path.is_symlink():
        completed = set()
        try:
            for line in audit_path.read_text(encoding="utf-8").splitlines():
                try:
                    event = json.loads(line)
                    if event.get("event") == "session_ended" and isinstance(event.get("recording"), str):
                        completed.add(event["recording"])
                except (ValueError, TypeError):
                    continue
        except OSError:
            return []
    results = []
    for path in root.glob("session_*.mp4"):
        try:
            if path.is_symlink() or not path.is_file():
                continue
            if completed is not None and path.name not in completed:
                continue
            resolved = path.resolve()
            if resolved.parent != root or resolved.is_symlink():
                continue
            stat = resolved.stat()
            results.append({"filename": resolved.name, "size_bytes": stat.st_size,
                            "modified_at": int(stat.st_mtime), "sha256": _sha256_path(resolved),
                            "has_workflow_events": resolved.with_suffix(".events.jsonl").is_file() and not resolved.with_suffix(".events.jsonl").is_symlink()})
        except (OSError, ValueError):
            continue
    return sorted(results, key=lambda item: item["modified_at"], reverse=True)


def delete_recording(filename: str, folder: Path = RECORDING_DIR) -> bool:
    """Delete one validated recording and append a durable audit event."""
    root, target = _recording_target(filename, folder)
    if not target.exists():
        return False
    if not target.is_file():
        raise ValueError("Recording target is not a regular file")
    digest = _sha256_path(target)
    size = target.stat().st_size
    target.unlink()
    target.with_suffix(".events.jsonl").unlink(missing_ok=True)
    _audit_recording_event(root, "recording_deleted", filename, sha256=digest, size_bytes=size)
    return True


def read_recording_chunk(filename: str, offset: int = 0, length: int = 131072,
                          folder: Path = RECORDING_DIR) -> dict:
    """Read a bounded chunk from one validated recording."""
    if type(offset) is not int or offset < 0:
        raise ValueError("Invalid recording offset")
    if type(length) is not int or not 1 <= length <= 262144:
        raise ValueError("Invalid recording chunk length")
    root, target = _recording_target(filename, folder)
    if not target.exists() or not target.is_file():
        raise FileNotFoundError(filename)
    total = target.stat().st_size
    if offset > total:
        raise ValueError("Recording offset exceeds file size")
    with target.open("rb") as stream:
        stream.seek(offset)
        chunk = stream.read(length)
    return {"filename": filename, "offset": offset,
            "data_b64": base64.b64encode(chunk).decode("ascii"),
            "total_bytes": total, "eof": offset + len(chunk) >= total,
            "sha256": _sha256_path(target)}


class SessionRecorder:
    def __init__(self, device_id: str, viewer_id: str, fps: int = 5,
                 max_duration_seconds: int = 1800, retention_count: int = 5,
                 max_storage_mb: int = 1024, text_opt_in: bool = False) -> None:
        self.text_opt_in = text_opt_in is True
        safe_device = re.sub(r"[^0-9A-Za-z_-]", "_", str(device_id))[:64] or "device"
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        self.folder = RECORDING_DIR
        self.path = self.folder / ("session_" + safe_device + "_" + stamp + ".mp4")
        self.audit_path = self.folder / "audit.jsonl"
        self.device_id = safe_device
        self.viewer_id = str(viewer_id)[:128]
        self.fps = max(1, min(int(fps), 10))
        self.max_duration_seconds = max(1, min(int(max_duration_seconds), 4 * 60 * 60))
        self.retention_count = max(1, min(int(retention_count), 100))
        self.max_storage_mb = max(100, min(int(max_storage_mb), 20480))
        self._stop = threading.Event()
        self._started = threading.Event()
        self._thread: threading.Thread | None = None
        self._error: BaseException | None = None
        self.sha256: str | None = None
        self.started_monotonic: float | None = None
        self.events_path = self.path.with_suffix(".events.jsonl")
        self._event_lock = threading.Lock()
        self._event_count = 0
        self._event_pressed: set[str] = set()
        self._event_last_pointer: tuple[float, float] | None = None

    @property
    def is_alive(self) -> bool:
        return bool(self._thread and self._thread.is_alive())

    def start(self) -> None:
        if self.is_alive:
            log.info("Session recorder start ignored; recorder already alive file=%s", self.path.name)
            return
        log.info("Session recorder startup requested file=%s fps=%s max_duration=%s", self.path.name, self.fps, self.max_duration_seconds)
        cleanup_recordings(self.folder, self.retention_count, self.max_storage_mb)
        self._thread = threading.Thread(target=self._record, name="rdp-session-recorder", daemon=True)
        self._thread.start()
        if not self._started.wait(12):
            self.stop()
            raise TimeoutError("Session recorder startup timed out")
        if self._error:
            raise RuntimeError("Session recorder could not initialize") from self._error

    def _audit(self, event: str, **fields) -> None:
        record = {"event": event, "at": datetime.now(timezone.utc).isoformat(),
                  "device_id": self.device_id, "viewer_id": self.viewer_id,
                  "recording": self.path.name, **fields}
        with self.audit_path.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n")
            stream.flush()
            os.fsync(stream.fileno())

    def record_control_event(self, message: dict) -> bool:
        """Persist replay-safe controls beside the MP4; never store typed text or clipboard."""
        if not isinstance(message, dict) or not self.is_alive or self.started_monotonic is None:
            return False
        event = message.get("event")
        elapsed = max(0, round((time.monotonic() - self.started_monotonic) * 1000))
        item = {"elapsed_ms": elapsed}
        if event == "mouse_move":
            x, y = message.get("x"), message.get("y")
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and 0 <= x <= 1 and 0 <= y <= 1:
                self._event_last_pointer = (round(float(x), 6), round(float(y), 6))
            return False
        if event == "mouse_down":
            x, y = message.get("x"), message.get("y")
            if not isinstance(x, (int, float)) or not isinstance(y, (int, float)) or not (0 <= x <= 1 and 0 <= y <= 1):
                return False
            self._event_last_pointer = (round(float(x), 6), round(float(y), 6))
            item.update({"event": "mouse_down", "x": round(float(x), 6), "y": round(float(y), 6),
                         "button": {0: "left", 1: "middle", 2: "right"}.get(message.get("button"), "left")})
            # Capture only semantic labels/roles near the click; never capture edit values.
            try:
                import pyautogui
                try:
                    from agent.workflow_engine import _semantic_anchor_at
                except ModuleNotFoundError:
                    from workflow_engine import _semantic_anchor_at
                screen_width, screen_height = pyautogui.size()
                if screen_width > 0 and screen_height > 0:
                    anchor = _semantic_anchor_at(round(float(x) * screen_width),
                                                 round(float(y) * screen_height))
                    if isinstance(anchor, dict):
                        safe_anchor = {key: str(anchor[key])[:100] for key in ("name", "role", "text")
                                       if isinstance(anchor.get(key), str) and anchor[key].strip()}
                        # Icon-only named UIA buttons may use a tiny grayscale patch as a last resort.
                        if safe_anchor.get("role", "").casefold() == "button" and not safe_anchor.get("name") and not safe_anchor.get("text"):
                            try:
                                import base64
                                from io import BytesIO
                                from PIL import ImageStat
                                px, py = round(float(x) * screen_width), round(float(y) * screen_height)
                                left, top = max(0, px - 16), max(0, py - 16)
                                right, bottom = min(screen_width, px + 16), min(screen_height, py + 16)
                                if right - left == 32 and bottom - top == 32:
                                    patch = pyautogui.screenshot(region=(left, top, 32, 32)).convert("L")
                                    if max(ImageStat.Stat(patch).stddev) >= 3:
                                        patch = patch.resize((48, 48))
                                        buffer = BytesIO()
                                        patch.save(buffer, format="PNG", optimize=True)
                                        encoded = base64.b64encode(buffer.getvalue()).decode("ascii")
                                        if len(encoded) <= 65536:
                                            safe_anchor["template_png"] = encoded
                                            safe_anchor.pop("role", None)
                            except Exception:
                                pass
                        if safe_anchor.get("name") or safe_anchor.get("text") or safe_anchor.get("template_png"):
                            item["anchor"] = safe_anchor
            except Exception:
                pass
        elif event == "text":
            special = str(message.get("key") or "").lower()
            if special:
                special = "esc" if special == "escape" else special
                if not self.text_opt_in or special not in {"enter", "tab", "esc", "backspace"}:
                    return False
                return all([self.record_control_event({"event": kind, "key": special}) for kind in ("key_down", "key_up")])
            value = str(message.get("value") or message.get("text") or "")
            if not self._may_record_text(value):
                return False
            item.update({"event": "text", "text": value, "text_opt_in": True})
        elif event in {"key_down", "key_up"}:
            typed = str(message.get("key", ""))
            key = str(message.get("key", "")).strip().lower()[:24]
            aliases = {"control": "ctrl", "escape": "esc", "arrowup": "up",
                       "arrowdown": "down", "arrowleft": "left", "arrowright": "right"}
            key = aliases.get(key, key)
            safe_keys = {"ctrl", "alt", "shift", "win", "enter", "tab", "esc", "backspace",
                         "delete", "up", "down", "left", "right", "home", "end",
                         "pageup", "pagedown", "space"}
            if key not in safe_keys:
                if key == "a" and event == "key_down" and "ctrl" in self._event_pressed:
                    item["event"] = "clear_input"
                    if self._event_last_pointer is None:
                        try:
                            import pyautogui
                            px, py = pyautogui.position()
                            sw, sh = pyautogui.size()
                            if sw > 1 and sh > 1:
                                self._event_last_pointer = (round(max(0.0, min(1.0, px / (sw - 1))), 6),
                                                                   round(max(0.0, min(1.0, py / (sh - 1))), 6))
                        except Exception:
                            pass
                    if self._event_last_pointer:
                        item.update({"x": self._event_last_pointer[0], "y": self._event_last_pointer[1]})
                elif (event == "key_down" and "ctrl" in self._event_pressed
                      and not self._event_pressed & {"alt", "win"} and key in set("cvxzysf")):
                    item.update({"event": "shortcut", "keys": ["ctrl", key]})
                elif (event == "key_down" and not self._event_pressed & {"ctrl", "alt", "win"}
                      and len(typed) == 1 and self._may_record_text(typed)):
                    item.update({"event": "text", "text": typed, "text_opt_in": True})
                else:
                    return False
            else:
                item.update({"event": event, "key": key})
                if event == "key_down":
                    self._event_pressed.add(key)
                else:
                    self._event_pressed.discard(key)
        elif event == "mouse_scroll":
            dx, dy = message.get("deltaX", 0), message.get("deltaY", 0)
            if not isinstance(dx, (int, float)) or not isinstance(dy, (int, float)) or abs(dx) > 2400 or abs(dy) > 2400:
                return False
            item.update({"event": "mouse_scroll", "delta_x": float(dx), "delta_y": float(dy)})
            x, y = message.get("x"), message.get("y")
            if (not isinstance(x, (int, float)) or not isinstance(y, (int, float))) and self._event_last_pointer:
                x, y = self._event_last_pointer
            if isinstance(x, (int, float)) and isinstance(y, (int, float)) and 0 <= x <= 1 and 0 <= y <= 1:
                item.update({"x": round(float(x), 6), "y": round(float(y), 6)})
        else:
            return False
        with self._event_lock:
            if self._event_count >= 10000:
                return False
            self.events_path.parent.mkdir(parents=True, exist_ok=True)
            if self.events_path.is_symlink():
                return False
            with self.events_path.open("a", encoding="utf-8") as stream:
                stream.write(json.dumps(item, ensure_ascii=False, sort_keys=True) + "\n")
                stream.flush()
                os.fsync(stream.fileno())
            self._event_count += 1
        return True

    def _may_record_text(self, value: str) -> bool:
        """Typed text is kept only after opt-in and never from a password field."""
        if not self.text_opt_in or not 0 < len(value) <= 2048:
            return False
        try:
            from agent.workflow_engine import _focused_is_password
        except ModuleNotFoundError:
            from workflow_engine import _focused_is_password
        return not _focused_is_password()

    def _record(self) -> None:
        writer = None
        try:
            import imageio_ffmpeg
            import mss
            with mss.mss() as capture:
                monitor = capture.monitors[1]
                width = int(monitor["width"]) & ~1
                height = int(monitor["height"]) & ~1
                if width < 2 or height < 2:
                    raise RuntimeError("Primary display dimensions are unavailable")
                self.folder.mkdir(parents=True, exist_ok=True)
                try:
                    writer = imageio_ffmpeg.write_frames(str(self.path), (width, height), fps=self.fps,
                        codec="libx264", pix_fmt_in="rgb24", pix_fmt_out="yuv420p", macro_block_size=2)
                except Exception:
                    writer = imageio_ffmpeg.write_frames(str(self.path), (width, height), fps=self.fps,
                        codec="mpeg4", pix_fmt_in="rgb24", pix_fmt_out="yuv420p", macro_block_size=2)
                writer.send(None)
                log.info("Session recorder capture initialized file=%s size=%sx%s fps=%s", self.path.name, width, height, self.fps)
                self.started_monotonic = time.monotonic()
                self._audit("session_started", started_at=datetime.now(timezone.utc).isoformat(),
                            max_duration_seconds=self.max_duration_seconds)
                self._started.set()
                while not self._stop.is_set():
                    if time.monotonic() - self.started_monotonic >= self.max_duration_seconds:
                        self._audit("session_auto_stopped", reason="maximum_duration")
                        self._stop.set()
                        break
                    frame = capture.grab(monitor)
                    rgb = frame.rgb
                    expected = width * height * 3
                    if len(rgb) != expected and len(rgb) > 0:
                        try:
                            from PIL import Image
                            fw, fh = int(frame.width), int(frame.height)
                            if fw > 0 and fh > 0 and len(rgb) == fw * fh * 3:
                                rgb = Image.frombytes("RGB", (fw, fh), rgb).resize((width, height), Image.Resampling.BILINEAR).tobytes()
                        except Exception:
                            pass
                    if len(rgb) != expected:
                        self._stop.wait(1 / self.fps)
                        continue
                    writer.send(rgb)
                    self._stop.wait(1 / self.fps)
                writer.close()
                writer = None
            digest = hashlib.sha256()
            with self.path.open("rb") as stream:
                for block in iter(lambda: stream.read(1024 * 1024), b""):
                    digest.update(block)
            self.sha256 = digest.hexdigest()
            self._audit("session_ended", ended_at=datetime.now(timezone.utc).isoformat(),
                        sha256=self.sha256, size_bytes=self.path.stat().st_size)
            cleanup_recordings(self.folder, self.retention_count, self.max_storage_mb)
        except BaseException as exc:
            self._error = exc
            log.exception("Background session recording failed file=%s", self.path.name)
            self._started.set()
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=15)
            if self._thread.is_alive():
                raise TimeoutError("Session recorder did not finalize within 15 seconds")
        if self._error:
            raise RuntimeError("Session recording failed") from self._error
