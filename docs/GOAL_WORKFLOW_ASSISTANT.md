# Goal-based workflow assistant

The assistant is optional and disabled by default. It uses the existing saved workflow library; it does not generate arbitrary desktop scripts or click coordinates from an LLM response.

## Environment

Set these variables in the Windows environment used to launch Remote Desk Pro:

- RDP_GROQ_PLANNER_ENABLED=true: enable goal-to-workflow selection.
- GROQ_API_KEY: Groq API key, read at runtime and never logged by this feature.
- RDP_PLANNER_MODEL=llama-3.3-70b-versatile: optional planner model override.
- GROQ_BASE_URL=https://api.groq.com/openai/v1: optional Groq-compatible API base.
- RDP_TTS_ALERTS=true: opt in to spoken Windows SAPI alerts; defaults off.

The Speak goal button records a short, explicit five-second microphone sample with sounddevice and uploads that sample to Groq Whisper (whisper-large-v3-turbo) for transcription. The transcript is shown for review; it is not automatically executed. This uses GROQ_API_KEY. Audio is not recorded continuously.

## Safety model

1. Stop local and semantic workflow recording before planning or voice capture. The UI blocks assistant planning while either recorder is active.
2. The planner sends the goal, foreground process/window title, and bounded semantic summaries of up to 30 recent local workflows. It omits coordinates, typed text, clipboard data, and secret values.
3. Coordinate-only workflows and workflows with unanchored click/text/scroll/drag actions are excluded.
4. Groq may select only an exact filename from the supplied candidates. The process and window must match the current foreground context, and confidence must be at least 0.75.
5. The UI rechecks the foreground application/window immediately before showing confirmation. The user must confirm before replay.
6. Assistant-selected replay sets require_semantic_targets=True; coordinate/normalized fallback clicks are blocked. Existing UIA/OCR/template/vision target resolution remains available.
7. A replay guard prevents the workflow recorder from capturing assistant-driven replay actions.
8. Spoken alerts are opt-in. Workflow failures, unresolved targets, human-verification pauses, and host audio-call failures can trigger Windows SAPI speech when RDP_TTS_ALERTS=true.

## Dependencies

No new mandatory packages are required. The implementation uses Python standard HTTP/audio-file libraries, existing sounddevice/numpy, and existing Windows pywin32 SAPI support. If the machine lacks an available microphone or SAPI voice, those features report an error and normal workflow replay remains available.
