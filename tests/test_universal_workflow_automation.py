import json
import threading
from types import SimpleNamespace
from unittest.mock import Mock

import agent.adaptive_replay as adaptive
import agent.workflow_engine as workflow_engine
from agent.workflow_engine import WorkflowReplayEngine


def _fake_pyautogui(monkeypatch, **overrides):
    fake = SimpleNamespace(
        FAILSAFE=True, KEYBOARD_KEYS={"ctrl", "tab", "enter"},
        size=lambda: (1000, 800), click=Mock(), hotkey=Mock(),
        keyDown=Mock(), keyUp=Mock(), scroll=Mock(), moveTo=Mock(),
    )
    for key, value in overrides.items():
        setattr(fake, key, value)
    monkeypatch.setitem(__import__("sys").modules, "pyautogui", fake)
    monkeypatch.setattr(workflow_engine, "detect_human_intervention", lambda: None)
    monkeypatch.setattr(workflow_engine.WorkflowReplayEngine, "_focus_process", staticmethod(lambda *_: None))
    monkeypatch.setattr(workflow_engine.time, "sleep", lambda *_: None)
    return fake


def _workflow(tmp_path, steps):
    path = tmp_path / "workflow_universal.json"
    path.write_text(json.dumps({
        "schema_version": 1, "coordinate_space": "normalized_0_to_1",
        "steps": steps,
    }), encoding="utf-8")
    return path


def test_conversion_generates_wait_for_from_recorded_semantic_anchor(tmp_path, monkeypatch):
    import agent.session_recorder as session_recorder
    from agent.workflow_engine import convert_session_recording_to_workflow

    recordings = tmp_path / "recordings"
    recordings.mkdir()
    video = recordings / "session_anchor.mp4"
    video.write_bytes(b"video-placeholder")
    sidecar = video.with_suffix(".events.jsonl")
    sidecar.write_text(json.dumps({
        "event": "mouse_down", "elapsed_ms": 100, "x": 0.4, "y": 0.5,
        "button": "left", "anchor": {"name": "Save", "role": "Button"},
    }) + "\n", encoding="utf-8")
    monkeypatch.setattr(session_recorder, "list_recordings",
                        lambda _root: [{"filename": video.name}])
    output = convert_session_recording_to_workflow(
        video.name, recordings_folder=recordings, workflow_root=tmp_path / "workflows"
    )
    step = json.loads(output.read_text(encoding="utf-8"))["steps"][0]
    assert step["wait_for"] == {"name": "Save", "role": "Button"}
    assert step["wait_timeout_seconds"] == 15
    assert step["scroll_until_found"] is True


def test_click_retry_escalates_uia_ocr_to_template(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    fake.click.side_effect = [RuntimeError("stale UIA target"), RuntimeError("OCR click miss"), None]
    path = _workflow(tmp_path, [{
        "action": "mouse_down", "x": 0.2, "y": 0.3,
        "anchor": {"name": "Icon", "role": "Button", "text": "Save", "template_png": "AA=="},
    }])
    monkeypatch.setattr(workflow_engine, "wait_for_target_stability", lambda *_args, **_kwargs: True)
    strategies = []
    def resolve(_step, _size, _bounds, *, strategy, **_kwargs):
        strategies.append(strategy)
        return {"x": 20, "y": 30, "strategy": strategy, "attempts": [strategy]}
    monkeypatch.setattr(workflow_engine, "resolve_target", resolve)
    result = WorkflowReplayEngine(tmp_path).replay(path, run_id="retry-test")
    assert strategies[:3] == ["uia", "ocr", "template"]
    assert fake.click.call_count == 3
    assert result["executed"] == 1
    assert result["adaptations"][0]["retry"] == 2


def test_icon_template_fallback_is_optional_and_bounded(monkeypatch):
    monkeypatch.setattr(adaptive, "_template_anchor", lambda _anchor, _size: (321, 123))
    result = adaptive.resolve_target(
        {"x": 0.1, "y": 0.1, "anchor": {"template_png": "AA=="}},
        (1000, 800), strategy="template",
    )
    assert (result["strategy"], result["x"], result["y"]) == ("template", 321, 123)


def test_default_popup_handler_is_invoked_during_replay(tmp_path, monkeypatch):
    _fake_pyautogui(monkeypatch)
    monkeypatch.setattr(workflow_engine, "dismiss_common_popups", lambda _bounds=None: True)
    path = _workflow(tmp_path, [{"action": "checkpoint"}])
    result = WorkflowReplayEngine(tmp_path).replay(path, run_id="popup-test")
    assert result["popup_events_handled"] == 1
    assert result["executed"] == 1


def test_runtime_variables_and_batch_rows_are_substituted(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    fake.hotkey.side_effect = lambda *_: pasted.append(clipboard["value"])
    pyperclip = SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    )
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [{"action": "paste_text", "text": "Hello {{name}} — {{phone}}"}])
    result = WorkflowReplayEngine(tmp_path).replay(
        path, batch_records=[
            {"name": "Asha", "phone": "+911111111111"},
            {"name": "Ravi", "phone": "+922222222222"},
        ], run_id="batch-test",
    )
    assert pasted == [
        "Hello Asha — +911111111111",
        "Hello Ravi — +922222222222",
    ]
    assert result["executed"] == 2


def test_checkpoint_resume_starts_after_last_completed_step(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    cancel = threading.Event()
    def hotkey(*_):
        pasted.append(clipboard["value"])
        if len(pasted) == 1:
            cancel.set()
    fake.hotkey.side_effect = hotkey
    pyperclip = SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    )
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [
        {"action": "paste_text", "text": "first"},
        {"action": "paste_text", "text": "second"},
    ])
    engine = WorkflowReplayEngine(tmp_path)
    first = engine.replay(path, run_id="resume-test", workflow_id=44, cancel_event=cancel)
    assert first["cancelled"] is True
    checkpoint = json.loads(__import__("pathlib").Path(first["checkpoint_path"]).read_text())
    assert checkpoint["last_completed_step_index"] == 0
    cancel.clear()
    second = engine.replay(path, run_id="resume-test", workflow_id=44, resume=True, cancel_event=cancel)
    assert pasted == ["first", "second"]
    assert second["executed"] == 1


def test_scroll_until_found_retries_offscreen_anchor(monkeypatch):
    fake = SimpleNamespace(scroll=Mock())
    monkeypatch.setitem(__import__("sys").modules, "pyautogui", fake)
    state = {"calls": 0}
    def resolver(_anchor, _bounds):
        state["calls"] += 1
        return (80, 90) if state["calls"] >= 2 else None
    monkeypatch.setattr(adaptive, "_uia_anchor", resolver)
    assert adaptive.wait_for_anchor(
        {"name": "Continue", "role": "Button"},
        timeout_seconds=1, scroll_until_found=True, max_scroll_attempts=3,
    )
    fake.scroll.assert_called_once_with(-3)


def test_captcha_pause_emits_status_and_waits_for_resume(tmp_path, monkeypatch):
    _fake_pyautogui(monkeypatch)
    class AlreadyResumed:
        def clear(self): pass
        def wait(self, _timeout): return True
    calls = {"count": 0}
    def detector():
        calls["count"] += 1
        return "captcha" if calls["count"] == 1 else None
    statuses = []
    path = _workflow(tmp_path, [{"action": "checkpoint"}])
    result = WorkflowReplayEngine(tmp_path).replay(
        path, run_id="human-test", human_detector=detector,
        resume_event=AlreadyResumed(),
        status_callback=lambda state, detail: statuses.append((state, detail)),
    )
    assert statuses and statuses[0][0] == "human_intervention_required"
    assert result["executed"] == 1
    assert result["cancelled"] is False


def test_sensitive_runtime_variables_are_not_substituted_or_checkpointed(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    fake.hotkey.side_effect = lambda *_: pasted.append(clipboard["value"])
    pyperclip = SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    )
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [{"action": "paste_text", "text": "{{password}} / {{name}}"}])
    result = WorkflowReplayEngine(tmp_path).replay(
        path, variables={"password": "must-not-inject", "name": "Nina"},
        workflow_id="privacy", run_id="privacy-test",
    )
    checkpoint = json.loads(__import__("pathlib").Path(result["checkpoint_path"]).read_text())
    assert pasted == ["{{password}} / Nina"]
    assert "password" not in checkpoint["variables"]
    assert checkpoint["variables"] == {"name": "Nina"}


def test_template_patch_payload_is_size_bounded():
    assert adaptive._template_anchor({"template_png": "A" * 90001}, (1000, 800)) is None


def test_icon_only_template_does_not_create_ambiguous_role_wait(tmp_path, monkeypatch):
    import agent.session_recorder as session_recorder
    from agent.workflow_engine import convert_session_recording_to_workflow

    recordings = tmp_path / "recordings"
    recordings.mkdir()
    video = recordings / "session_icon.mp4"
    video.write_bytes(b"video-placeholder")
    video.with_suffix(".events.jsonl").write_text(json.dumps({
        "event": "mouse_down", "elapsed_ms": 10, "x": 0.4, "y": 0.5,
        "button": "left", "anchor": {"template_png": "AA=="},
    }) + "\n", encoding="utf-8")
    monkeypatch.setattr(session_recorder, "list_recordings",
                        lambda _root: [{"filename": video.name}])
    output = convert_session_recording_to_workflow(
        video.name, recordings_folder=recordings, workflow_root=tmp_path / "workflows"
    )
    step = json.loads(output.read_text(encoding="utf-8"))["steps"][0]
    assert step["anchor"]["template_png"] == "AA=="
    assert "wait_for" not in step


def test_csv_rows_drive_batch_variable_substitution(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    fake.hotkey.side_effect = lambda *_: pasted.append(clipboard["value"])
    pyperclip = SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    )
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [{"action": "paste_text", "text": "{{candidate}}:{{city}}"}])
    result = WorkflowReplayEngine(tmp_path).replay(
        path, csv_text="candidate,city\nAsha,Ahmedabad\nRavi,Jaipur\n",
        run_id="csv-test",
    )
    assert pasted == ["Asha:Ahmedabad", "Ravi:Jaipur"]
    assert result["executed"] == 2


def test_csv_rejects_duplicate_headers(tmp_path, monkeypatch):
    _fake_pyautogui(monkeypatch)
    path = _workflow(tmp_path, [{"action": "checkpoint"}])
    import pytest
    with pytest.raises(ValueError, match="unique"):
        WorkflowReplayEngine(tmp_path).replay(
            path, csv_text="name,name\nA,B\n", run_id="bad-csv"
        )


def test_resume_restores_checkpointed_safe_variables(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    cancel = threading.Event()
    def hotkey(*_):
        pasted.append(clipboard["value"])
        if len(pasted) == 1:
            cancel.set()
    fake.hotkey.side_effect = hotkey
    pyperclip = SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    )
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [
        {"action": "paste_text", "text": "begin"},
        {"action": "paste_text", "text": "{{customer}}"},
    ])
    engine = WorkflowReplayEngine(tmp_path)
    engine.replay(path, variables={"customer": "Mira"}, workflow_id=88,
                  run_id="restore-vars", cancel_event=cancel)
    cancel.clear()
    result = engine.replay(path, workflow_id=88, run_id="restore-vars",
                           resume=True, cancel_event=cancel)
    assert pasted == ["begin", "Mira"]
    assert result["executed"] == 1


def test_template_miss_falls_back_to_relative_coordinates(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    path = _workflow(tmp_path, [{
        "action": "mouse_down", "x": 0.25, "y": 0.75,
        "anchor": {"name": "Icon", "role": "Button", "text": "Run", "template_png": "AA=="},
    }])
    monkeypatch.setattr(workflow_engine, "wait_for_target_stability", lambda *_args, **_kwargs: True)
    strategies = []
    def resolve(_step, _size, _bounds, *, strategy, **_kwargs):
        strategies.append(strategy)
        if strategy in {"uia", "ocr", "template", "vision"}:
            return {"x": 0, "y": 0, "strategy": "unresolved", "attempts": []}
        return {"x": 250, "y": 600, "strategy": "relative", "attempts": ["relative"]}
    monkeypatch.setattr(workflow_engine, "resolve_target", resolve)
    result = WorkflowReplayEngine(tmp_path).replay(path, run_id="template-miss")
    assert strategies == ["uia", "ocr", "template", "vision", "relative"]
    fake.click.assert_called_once_with(250, 600, button="left")
    assert result["executed"] == 1

def test_resumable_row_cursor_and_extracted_buffer_restore_across_runs(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    pasted = []
    cancel = threading.Event()
    def hotkey(*_):
        pasted.append(clipboard["value"])
        if len(pasted) == 1:
            cancel.set()
    fake.hotkey.side_effect = hotkey
    pyperclip = SimpleNamespace(paste=lambda: clipboard["value"],
                                copy=lambda value: clipboard.update(value=str(value)))
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [{"action": "paste_text", "text": "{{candidate}}"}])
    engine = WorkflowReplayEngine(tmp_path)
    rows = [{"candidate": "A"}, {"candidate": "B"}, {"candidate": "C"}]
    first = engine.replay(path, workflow_id="persistent-rows", batch_records=rows,
                          extracted_buffer={"items": ["saved", "buffer"]}, cancel_event=cancel)
    assert first["cancelled"] is True and first["row_cursor"] == 1
    checkpoint = json.loads(__import__("pathlib").Path(first["checkpoint_path"]).read_text())
    assert checkpoint["row_cursor"] == 1
    assert checkpoint["extracted_buffer"] == {"items": ["saved", "buffer"]}
    cancel.clear()
    second = engine.replay(path, workflow_id="persistent-rows", batch_records=rows,
                           resume=True, cancel_event=cancel)
    assert pasted == ["A", "B", "C"]
    assert second["row_cursor"] == 3
    assert second["extracted_buffer"] == {"items": ["saved", "buffer"]}


def test_extracted_buffer_checkpoint_redacts_sensitive_keys(tmp_path):
    engine = WorkflowReplayEngine(tmp_path)
    checkpoint = tmp_path / "checkpoint.json"
    engine._save_checkpoint(checkpoint, workflow_id="safe", run_id="safe-run",
                            batch_index=0, step_index=1, variables={},
                            extracted_buffer={"rows": [{"name": "A", "api_token": "do-not-save"}]})
    saved = json.loads(checkpoint.read_text())
    assert saved["extracted_buffer"] == {"rows": [{"name": "A"}]}


def test_semantic_actions_are_dispatched_and_verified(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch, dragTo=Mock())
    clipboard = {"value": ""}
    pyperclip = SimpleNamespace(paste=lambda: clipboard["value"],
                                copy=lambda value: clipboard.update(value=str(value)))
    monkeypatch.setitem(__import__("sys").modules, "pyperclip", pyperclip)
    path = _workflow(tmp_path, [
        {"action": "paste_text", "text": "typed"},
        {"action": "hotkey", "keys": ["ctrl", "tab"]},
        {"action": "drag", "x": 0.1, "y": 0.2, "end_x": 0.8, "end_y": 0.9},
        {"action": "mouse_scroll", "delta_y": 120},
    ])
    verified = []
    result = WorkflowReplayEngine(tmp_path).replay(
        path, action_verifier=lambda step, before, after: verified.append(step["action"]) or True
    )
    assert result["executed"] == 4
    assert verified == ["paste_text", "hotkey", "drag", "mouse_scroll"]
    fake.hotkey.assert_any_call("ctrl", "tab")
    fake.dragTo.assert_called_once()
    fake.scroll.assert_called_once_with(1)


def test_click_verification_failure_self_heals_using_next_strategy(tmp_path, monkeypatch):
    fake = _fake_pyautogui(monkeypatch)
    path = _workflow(tmp_path, [{"action": "mouse_down", "x": 0.2, "y": 0.3,
                                "anchor": {"name": "Save", "role": "Button", "text": "Save"}}])
    monkeypatch.setattr(workflow_engine, "wait_for_target_stability", lambda *_a, **_k: True)
    strategies = []
    def resolve(_step, _size, _bounds, *, strategy, **_kwargs):
        strategies.append(strategy)
        return {"x": 20, "y": 30, "strategy": strategy, "attempts": [strategy]}
    monkeypatch.setattr(workflow_engine, "resolve_target", resolve)
    checks = iter([False, True])
    result = WorkflowReplayEngine(tmp_path).replay(
        path, click_verifier=lambda _step, _resolved: next(checks), run_id="verify-heal"
    )
    assert strategies[:2] == ["uia", "ocr"]
    assert fake.click.call_count == 2
    assert result["executed"] == 1


def test_text_recording_requires_explicit_opt_in_and_replay_opt_in(tmp_path, monkeypatch):
    import sys
    import agent.session_recorder as session_recorder

    monkeypatch.setattr(workflow_engine, "_focused_is_password", lambda: False)
    denied = session_recorder.SessionRecorder("device", "viewer", text_opt_in=False)
    allowed = session_recorder.SessionRecorder("device", "viewer", text_opt_in=True)
    assert denied._may_record_text("hello") is False
    assert allowed._may_record_text("hello") is True

    fake = _fake_pyautogui(monkeypatch)
    clipboard = {"value": ""}
    monkeypatch.setitem(sys.modules, "pyperclip", SimpleNamespace(
        paste=lambda: clipboard["value"],
        copy=lambda value: clipboard.update(value=str(value)),
    ))
    path = tmp_path / "workflow_text_v2.json"
    path.write_text(json.dumps({
        "schema_version": 2, "coordinate_space": "normalized_0_to_1",
        "steps": [{"id": "text-1", "action": "paste", "value": "hello",
                   "text_opt_in": True}],
    }), encoding="utf-8")

    denied_replay = WorkflowReplayEngine(tmp_path).replay(path, run_id="text-denied")
    assert denied_replay["status"] == "failed"
    assert denied_replay["executed"] == 0
    assert "explicit allow_text_replay=True" in denied_replay["failure_reason"]

    allowed_replay = WorkflowReplayEngine(tmp_path).replay(
        path, run_id="text-allowed", allow_text_replay=True
    )
    assert allowed_replay["status"] == "completed"
    assert allowed_replay["executed"] == 1
    fake.hotkey.assert_called_once_with("ctrl", "v")


def test_verification_failure_checkpoints_and_calls_human_hook(tmp_path, monkeypatch):
    _fake_pyautogui(monkeypatch)
    path = _workflow(tmp_path, [
        {"action": "checkpoint"},
        {"action": "checkpoint"},
        {"action": "checkpoint"},
    ])
    verification_calls = []
    human_calls = []

    def verify(_step, _before, _after):
        verification_calls.append(True)
        return len(verification_calls) == 1

    def human_hook(step, index, reason):
        human_calls.append((step["action"], index, reason))

    result = WorkflowReplayEngine(tmp_path).replay(
        path, run_id="verification-human",
        action_verifier=verify, human_hook=human_hook,
    )

    assert result["status"] == "failed"
    assert result["executed"] == 1
    assert result["failed_step_index"] == 1
    assert human_calls and human_calls[0][1] == 1
    assert "verification failed" in human_calls[0][2].casefold()

    checkpoint = json.loads(__import__("pathlib").Path(result["checkpoint_path"]).read_text())
    assert checkpoint["last_completed_step_index"] == 0

    log_path = __import__("pathlib").Path(result["replay_log_path"])
    events = [json.loads(line) for line in log_path.read_text().splitlines()]
    assert [event["result"] for event in events] == ["success", "failed"]
    assert events[-1]["failure_reason"] == "Post-action verification failed"
