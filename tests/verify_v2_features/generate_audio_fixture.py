"""Create a deterministic 48 kHz mono PCM WAV for fake microphone capture."""
from __future__ import annotations
import math, struct, wave
from pathlib import Path

def generate(path: Path, seconds: float = 12.0, sample_rate: int = 48000) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1); out.setsampwidth(2); out.setframerate(sample_rate)
        frames = bytearray()
        for i in range(int(seconds * sample_rate)):
            sample = int(5000 * math.sin(2 * math.pi * 440 * i / sample_rate)
                         + 1800 * math.sin(2 * math.pi * 660 * i / sample_rate))
            frames.extend(struct.pack("<h", sample))
        out.writeframes(frames)
    with wave.open(str(path), "rb") as audio:
        assert audio.getnchannels() == 1 and audio.getframerate() == sample_rate
        assert audio.getsampwidth() == 2 and audio.getnframes() >= sample_rate * 4
    return path

if __name__ == "__main__":
    result = generate(Path("artifacts/v2-audio/fake-microphone.wav"))
    print(f"Created {result}: {result.stat().st_size} bytes")
