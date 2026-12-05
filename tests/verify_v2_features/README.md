# V2 Feature Verification

This suite tests only (A) authenticated bidirectional WebRTC Audio Call and (B) control-event recording, saved workflow conversion/library, and ordered replay. It does not test or add speech-to-text or voice-to-workflow transcription.

## Feature A
Two isolated Chromium contexts use fake microphone permission/device and a generated non-silent PCM WAV stream. A Viewer browser runs the real Remote Desk Pro UI. A second context acts as an authenticated host WebSocket peer and WebRTC audio peer through the real backend relay. The test clicks Audio Call, validates offer/answer/ICE negotiation, connected ICE and non-zero audio RTP bytes, then hangs up and verifies track/peer cleanup.

## Feature B
The same real UI session starts and stops Control-Event Recording, dispatches mouse move/click and keyboard events through the remote-control canvas, retrieves a completed recording with an event sidecar, converts it to a workflow export, persists it via the owner-scoped workflow API, refreshes the library, and clicks the per-item Play action. The host peer captures the exact workflow_run steps and sends a completion status. Browser Host Simulator workflows explicitly include bounded sandbox text steps (maximum 512 characters) so typed test input can be visibly replayed; this does not change the desktop-host workflow policy, which continues to exclude printable typed text. Python tests exercise SessionRecorder, the converter, WorkflowReplayEngine, and API persistence/dispatch order using isolated temporary directories and in-memory SQLite.

## Local CI stack
The workflow uses an ephemeral SQLite DB and a Vite proxy to local FastAPI/Uvicorn. No physical host, microphone, live account, or secrets are required. Set RDP_BASE_URL plus RDP_TEST_EMAIL / RDP_TEST_PASSWORD only to test staging.

Install: python -m pip install -r requirements-dev.txt -r agent/requirements.txt; npm --prefix frontend install; python tests/verify_v2_features/generate_audio_fixture.py.

Start backend with APP_SECRET_KEY, DATABASE_URL=sqlite:////tmp/rdp-v2-test.db, APP_ENV=development and uvicorn backend.main:app --host 127.0.0.1 --port 8000. Start frontend with npm --prefix frontend run dev -- --config ../tests/verify_v2_features/vite.config.mjs. Run node tests/verify_v2_features/audio_and_recording.e2e.mjs and python -m pytest -q tests/verify_v2_features.

No application source is modified by this suite. Production changes are permitted only after a reproducible failure proves a defect in Audio Call or Control-Event Recording / Workflow Replay.
