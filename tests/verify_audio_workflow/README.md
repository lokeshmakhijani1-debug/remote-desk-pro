# Audio to Voice Workflow Verification

This isolated acceptance suite does not modify or import application implementation helpers.

It generates spoken synthetic audio with Edge TTS, converts it using FFmpeg to 16 kHz mono 16-bit PCM WAV, launches headless Chromium with a fake microphone, and verifies the real recording UI's MediaRecorder upload. It then checks speech transcription, workflow compilation (trigger/actions/nodes/edges), persistence/retrieval through the workflow API, and a safe dry-run trigger.

The suite deliberately fails rather than skipping when a required capability or endpoint is missing. The current Remote Desk Pro backend has workflow save/list/run routes and WebRTC audio-call signaling, but no discovered speech-transcription or voice-workflow compiler route. Its current workflow persistence contract also validates a private steps schema. The current run route requires an approved live host, not a host-independent dry-run. Consequently, an initial run is expected to expose these gaps without changing application code.

Environment:
- APP_BASE_URL: deployed or local app URL
- VOICE_TEST_EMAIL and VOICE_TEST_PASSWORD: browser test account
- VOICE_API_TOKEN: bearer token for API tests
- VOICE_TEST_DEVICE_ID: owned device ID for the dry-run contract
- Optional overrides: VOICE_AUDIO_UPLOAD_PATH, VOICE_RECORD_START_LABEL, VOICE_RECORD_STOP_LABEL, VOICE_TRANSCRIBE_PATH, VOICE_WORKFLOW_COMPILE_PATH, VOICE_WORKFLOW_DRY_RUN_PATH

Local run:
1. Install Python packages: edge-tts, httpx, pytest.
2. Install FFmpeg.
3. Run python tests/verify_audio_workflow/generate_fixture.py.
4. Install frontend dependencies and Chromium: npm --prefix frontend install; npx --prefix frontend playwright install --with-deps chromium.
5. Run node tests/verify_audio_workflow/mediarecorder.e2e.mjs.
6. Run python -m pytest -q tests/verify_audio_workflow.

No physical microphone is needed. The generated WAV is an ephemeral CI artifact, not a tracked binary.
