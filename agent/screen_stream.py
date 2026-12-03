"""Adaptive screen-stream pacing and image quality policy."""
from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ScreenStreamPolicy:
    quality: str = "auto"
    interval_seconds: float = 0.25
    monitor_index: int = 1

    def set_quality(self, value: str) -> bool:
        if value not in {"auto", "low_data"}:
            return False
        self.quality = value
        return True

    def capture_options(self) -> tuple[tuple[int, int], int]:
        return ((1280, 720), 44) if self.quality == "low_data" else ((1600, 900), 62)

    @staticmethod
    def should_send_frame(changed: bool, recent_input: bool, initial_frame: bool = False) -> bool:
        """Send the first frame, changed pixels, or a short post-input refresh."""
        return bool(initial_frame or changed or recent_input)

    def next_interval(self, changed: bool, recent_input: bool = False) -> float:
        """Ramp toward active cadence on motion and settle at 0.8–1 FPS when idle."""
        active_target = 0.34 if self.quality == "low_data" else 0.22
        idle_target = 1.25 if self.quality == "low_data" else 1.0
        if changed or recent_input:
            self.interval_seconds = max(active_target, self.interval_seconds - 0.16)
        else:
            self.interval_seconds = min(idle_target, self.interval_seconds + 0.15)
        return self.interval_seconds
