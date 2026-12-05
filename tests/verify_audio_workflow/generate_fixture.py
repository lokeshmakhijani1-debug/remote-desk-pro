"""Generate synthetic speech for headless browser audio capture."""
from __future__ import annotations
import argparse, asyncio, subprocess, wave
from pathlib import Path

TEXT = "Create an automated workflow to screen incoming resumes and notify HR."

async def synthesize(output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    mp3, wav = output_dir / "workflow_instruction.mp3", output_dir / "workflow_instruction.wav"
    import edge_tts
    await edge_tts.Communicate(TEXT, voice="en-US-AriaNeural", rate="+0%").save(str(mp3))
    subprocess.run(["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-i", str(mp3),
                    "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(wav)], check=True)
    mp3.unlink(missing_ok=True)
    with wave.open(str(wav), "rb") as audio:
        assert (audio.getnchannels(), audio.getframerate(), audio.getsampwidth(), audio.getcomptype()) == (1, 16000, 2, "NONE")
        assert audio.getnframes() >= 16000
    return wav

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/audio"))
    path = asyncio.run(synthesize(parser.parse_args().output_dir))
    print(f"Created {path} ({path.stat().st_size} bytes)")
