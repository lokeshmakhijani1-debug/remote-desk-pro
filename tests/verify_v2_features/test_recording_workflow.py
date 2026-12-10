"""Isolated acceptance tests for V2 control-event recording and workflow replay."""
import json
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

import agent.session_recorder as session_recorder
from agent.session_recorder import SessionRecorder
from agent.workflow_engine import convert_session_recording_to_workflow, WorkflowReplayEngine
from backend import main
from backend.database import Base, User, Device
from backend.security import hash_secret, issue_token
from fastapi import HTTPException


def test_control_events_convert_to_ordered_nonempty_workflow(tmp_path, monkeypatch):
    recording_dir, workflow_dir = tmp_path / "recordings", tmp_path / "workflows"
    monkeypatch.setattr(session_recorder, "RECORDING_DIR", recording_dir)
    monkeypatch.setattr(SessionRecorder, "is_alive", property(lambda self: True))
    recorder = SessionRecorder("host001", "viewer001", fps=1)
    recorder.started_monotonic = time.monotonic()
    assert recorder.record_control_event({"event": "mouse_move", "x": .25, "y": .75}) is False
    assert recorder.record_control_event({"event": "mouse_down", "x": .25, "y": .75, "button": 0})
    assert recorder.record_control_event({"event": "key_down", "key": "enter"})
    assert recorder.record_control_event({"event": "key_up", "key": "enter"})
    video = recorder.path
    video.parent.mkdir(parents=True, exist_ok=True)
    video.write_bytes(b"headless-video-placeholder")
    converted = convert_session_recording_to_workflow(video.name, recording_dir, workflow_dir)
    workflow = json.loads(converted.read_text(encoding="utf-8"))
    assert workflow["steps"] and workflow["step_count"] == len(workflow["steps"])
    assert [step["action"] for step in workflow["steps"]] == ["mouse_down", "key_down", "key_up"]
    assert workflow["steps"][0]["x"] == .25 and workflow["steps"][0]["y"] == .75
    assert workflow["privacy"]["typed_text_recorded"] is False
    assert workflow["privacy"]["clipboard_recorded"] is False


def test_workflow_replay_engine_dispatches_steps_in_saved_order(tmp_path, monkeypatch):
    workflow_dir = tmp_path / "workflows"
    workflow_dir.mkdir()
    workflow_path = workflow_dir / "workflow_ordered.json"
    steps = [
        {"action": "mouse_down", "x": .2, "y": .3, "coordinate_mode": "screen", "button": "left", "delay_ms": 0},
        {"action": "key_down", "key": "enter", "delay_ms": 0},
        {"action": "key_up", "key": "enter", "delay_ms": 0},
    ]
    workflow_path.write_text(json.dumps({
        "schema_version": 1, "coordinate_space": "normalized_0_to_1", "steps": steps
    }), encoding="utf-8")
    calls = []
    fake = SimpleNamespace(
        FAILSAFE=True, KEYBOARD_KEYS={"enter"}, size=lambda: (100, 100),
        click=lambda *a, **k: calls.append(("mouse_down", a, k)),
        keyDown=lambda *a, **k: calls.append(("key_down", a, k)),
        keyUp=lambda *a, **k: calls.append(("key_up", a, k)),
    )
    import sys
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    import agent.workflow_engine as engine_module
    monkeypatch.setattr(engine_module, "resolve_target", lambda *_a, **_k: {"x": 20, "y": 30, "strategy": "test", "attempts": 1})
    monkeypatch.setattr(engine_module, "dismiss_known_popups", lambda *_a, **_k: False)
    monkeypatch.setattr(engine_module.time, "sleep", lambda *_a: None)
    result = WorkflowReplayEngine(workflow_dir).replay(workflow_path)
    assert result["executed"] == 3
    assert [call[0] for call in calls] == ["mouse_down", "key_down", "key_up"]


@pytest.fixture
def api_client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as db:
        owner = User(email="v2-replay-owner@example.test", password_hash=hash_secret("test-password"), role="admin")
        db.add(owner); db.commit(); db.refresh(owner)
        token = issue_token(str(owner.id), owner.role)
        device_id = "V2TEST001"
        db.add(Device(device_id=device_id, owner_id=owner.id, name="Replay test host",
                      secret_hash=hash_secret("agent-secret-placeholder"),
                      password_hash=hash_secret("dynamic-password"),
                      password_expires_at=datetime.now(timezone.utc)))
        db.commit()
    def override_db():
        with Session() as db:
            yield db
    main.app.dependency_overrides[main.db_session] = override_db
    try:
        with TestClient(main.app) as client:
            yield client, token, device_id
    finally:
        main.app.dependency_overrides.pop(main.db_session, None)
        Base.metadata.drop_all(engine)
        engine.dispose()


def test_saved_workflow_run_dispatches_exact_ordered_steps(api_client, monkeypatch):
    client, token, device_id = api_client
    headers = {"Authorization": "Bearer " + token}
    steps = [
        {"action": "mouse_down", "x": .2, "y": .3, "coordinate_mode": "screen", "button": "left", "delay_ms": 0},
        {"action": "key_down", "key": "enter", "delay_ms": 5},
        {"action": "key_up", "key": "enter", "delay_ms": 5},
    ]
    workflow = {"schema_version": 1, "coordinate_space": "normalized_0_to_1", "name": "Ordered replay",
                "steps": steps, "privacy": {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": True}}
    saved = client.post("/api/workflows", headers=headers, json={"workflow": workflow, "source_recording": "session_test.mp4"})
    assert saved.status_code == 200
    workflow_id = saved.json()["id"]
    persisted = client.get("/api/workflows", headers=headers)
    assert persisted.status_code == 200 and persisted.json()[0]["step_count"] == 3

    class FakeHost:
        def __init__(self): self.messages = []
        async def send_json(self, message): self.messages.append(message)
    host = FakeHost()
    monkeypatch.setitem(main.hub.hosts, device_id, host)
    main.hub.approved.add(device_id)
    fake_viewer = object()
    main.hub.viewers[device_id] = {fake_viewer}
    main.hub.viewer_owners[device_id] = {fake_viewer: 1}
    try:
        response = client.post(f"/api/workflows/{workflow_id}/run", headers=headers, json={"device_id": device_id})
        assert response.status_code == 200
        dispatched = host.messages[0]
        assert dispatched["type"] == "workflow_run"
        assert dispatched["workflow_id"] == workflow_id
        assert dispatched["workflow"]["steps"] == steps
    finally:
        main.hub.approved.discard(device_id)
        main.hub.viewers.pop(device_id, None)
        main.hub.viewer_owners.pop(device_id, None)
        main.hub.hosts.pop(device_id, None)


def test_browser_host_workflow_allows_sandbox_text_and_pointer_moves_only():
    browser_workflow = {
        "schema_version": 1, "coordinate_space": "normalized_0_to_1",
        "name": "Browser sandbox replay", "tags": ["browser-host", "control-events"],
        "steps": [
            {"action": "mouse_move", "x": .4, "y": .5, "delay_ms": 0},
            {"action": "mouse_down", "x": .3, "y": .7, "button": "left", "delay_ms": 0},
            {"action": "text", "text": "Hello from Phone 2", "delay_ms": 0},
        ],
    }
    clean = main._private_workflow_payload(browser_workflow)
    assert [step["action"] for step in clean["steps"]] == ["mouse_move", "mouse_down", "text"]
    assert clean["privacy"]["typed_text_recorded"] is True
    assert clean["privacy"]["clipboard_recorded"] is False
    with pytest.raises(HTTPException) as error:
        main._private_workflow_payload({**browser_workflow, "tags": ["desktop"]})
    assert error.value.status_code == 422
