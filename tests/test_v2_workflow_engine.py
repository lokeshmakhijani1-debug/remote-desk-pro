import agent.workflow_engine as workflow_engine
from agent.workflow_engine import WorkflowRecorder,WorkflowReplayEngine

def test_recorder_stores_normalized_actions_but_not_typed_text(tmp_path):
    import json
    r=WorkflowRecorder(tmp_path);r.set_enabled(True)
    r.record_control({"event":"mouse_down","x":.25,"y":.75,"button":0})
    r.record_control({"event":"text_input","text":"do-not-store"})
    path=r.set_enabled(False)
    data=json.loads(path.read_text())
    assert data["steps"][0]["x"]==.25 and "text" not in data["steps"][0]
    assert data["privacy"]["typed_text_recorded"] is False

def test_replay_dry_run_is_non_destructive(tmp_path):
    import json
    p=tmp_path/"workflow_demo.json"
    p.write_text(json.dumps({"schema_version":1,"coordinate_space":"normalized_0_to_1","steps":[{"action":"mouse_down","x":.5,"y":.5}]}))
    result=WorkflowReplayEngine(tmp_path).replay(p,dry_run=True)
    assert result["dry_run"] and result["executed"]==0

def test_recorder_caps_workflow_size(tmp_path):
    import json
    r=WorkflowRecorder(tmp_path);r.set_enabled(True)
    for _ in range(10050):r.record_control({"event":"key_down","key":"a"})
    r.set_enabled(False)
    assert len(json.loads(r.last_saved.read_text())["steps"])<=10000


def test_recorder_emits_context_checkpoints(tmp_path, monkeypatch):
    contexts=[{"window_title":"Editor","process_name":"editor.exe","application":"editor","window_bounds":[0,0,1000,800]}, {"window_title":"Browser","process_name":"browser.exe","application":"browser","window_bounds":[0,0,1200,900]}]
    monkeypatch.setattr(workflow_engine,"_active_context",lambda:contexts.pop(0) if contexts else {"window_title":"Browser","process_name":"browser.exe","application":"browser","window_bounds":[0,0,1200,900]})
    r=WorkflowRecorder(tmp_path);r.set_enabled(True)
    r.record_control({"event":"key_down","key":"ctrl"})
    r.record_control({"event":"key_down","key":"l"})
    p=r.set_enabled(False)
    data=__import__("json").loads(p.read_text())
    assert any(step["action"]=="checkpoint" for step in data["steps"])



def test_workflow_directory_defaults_to_appdata(monkeypatch, tmp_path):
    monkeypatch.setenv("APPDATA", str(tmp_path))
    monkeypatch.delenv("RDP_WORKFLOW_DIR", raising=False)
    assert workflow_engine.workflow_directory() == tmp_path / "RemoteDeskPro" / "workflows"


def test_workflow_metadata_is_local_and_sanitized(tmp_path, monkeypatch):
    import json
    monkeypatch.setenv("RDP_WORKFLOW_DIR", str(tmp_path))
    recorder = WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    recorder.record_control({"event": "key_down", "key": "a"})
    original = recorder.set_enabled(False)
    saved = workflow_engine.annotate_workflow(original, "  Reset   Browser  ",
                                               ["support", "support", "  browser  "],
                                               "  Private technician note  ")
    data = json.loads(saved.read_text(encoding="utf-8"))
    assert data["name"] == "Reset Browser"
    assert data["tags"] == ["support", "browser"]
    assert data["notes"] == "Private technician note"
    assert data["is_public"] is False
    assert data["privacy"]["local_only"] is True
    assert not original.exists()


def test_workflow_history_lists_only_json_files(tmp_path):
    import json
    (tmp_path / "one.json").write_text(json.dumps({"name": "One"}), encoding="utf-8")
    (tmp_path / "ignored.json.tmp").write_text("{}", encoding="utf-8")
    (tmp_path / "two.json").write_text("{}", encoding="utf-8")
    assert {p.name for p in workflow_engine.list_workflows(tmp_path)} == {"one.json", "two.json"}


def test_recorder_redacts_printable_keys_but_records_ctrl_a_clear_action(tmp_path):
    import json
    recorder = WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    recorder.record_control({"event": "key_down", "key": "ctrl"})
    recorder.record_control({"event": "key_down", "key": "a"})
    recorder.record_control({"event": "key_up", "key": "a"})
    recorder.record_control({"event": "key_up", "key": "ctrl"})
    path = recorder.set_enabled(False)
    steps = json.loads(path.read_text(encoding="utf-8"))["steps"]
    assert any(step["action"] == "clear_input" for step in steps)
    assert all(step.get("key") != "a" for step in steps)


def test_replay_dispatches_recorded_mouse_keyboard_and_scroll_events(tmp_path, monkeypatch):
    import json
    import sys
    from types import SimpleNamespace
    from unittest.mock import Mock

    path = tmp_path / "workflow_dispatch.json"
    path.write_text(json.dumps({
        "schema_version": 1,
        "coordinate_space": "normalized_0_to_1",
        "steps": [
            {"action": "mouse_down", "x": 0.25, "y": 0.75, "button": "right", "delay_ms": 0},
            {"action": "key_down", "key": "ctrl", "delay_ms": 0},
            {"action": "key_up", "key": "ctrl", "delay_ms": 0},
            {"action": "mouse_scroll", "delta_x": 0, "delta_y": 240, "delay_ms": 0},
        ],
    }), encoding="utf-8")
    fake = SimpleNamespace(FAILSAFE=True, KEYBOARD_KEYS={"ctrl", "enter"}, size=lambda: (100, 100),
                           click=Mock(), keyDown=Mock(), keyUp=Mock(), scroll=Mock(), moveTo=Mock(), hotkey=Mock())
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    monkeypatch.setattr(workflow_engine, "resolve_target", lambda *a, **k: {"x": 25, "y": 75, "strategy": "coordinates", "attempts": 1})
    monkeypatch.setattr(workflow_engine, "dismiss_known_popups", lambda *a, **k: False)
    monkeypatch.setattr(workflow_engine.time, "sleep", lambda *_: None)
    result = WorkflowReplayEngine(tmp_path).replay(path)
    assert result["executed"] == 4
    fake.click.assert_called_once_with(25, 75, button="right")
    fake.keyDown.assert_called_once_with("ctrl")
    fake.keyUp.assert_called_once_with("ctrl")
    fake.scroll.assert_called_once_with(2)


def test_replay_releases_held_keys_when_cancelled(tmp_path, monkeypatch):
    import json
    import sys
    import threading
    from types import SimpleNamespace
    from unittest.mock import Mock

    path = tmp_path / "workflow_cancel.json"
    path.write_text(json.dumps({
        "schema_version": 1, "coordinate_space": "normalized_0_to_1",
        "steps": [{"action": "key_down", "key": "ctrl", "delay_ms": 0},
                  {"action": "key_down", "key": "shift", "delay_ms": 10}],
    }), encoding="utf-8")
    cancel = threading.Event()
    key_down = Mock(side_effect=lambda _key: cancel.set())
    fake = SimpleNamespace(FAILSAFE=True, KEYBOARD_KEYS={"ctrl", "shift"}, size=lambda: (100, 100),
                           keyDown=key_down, keyUp=Mock())
    monkeypatch.setitem(sys.modules, "pyautogui", fake)
    monkeypatch.setattr(workflow_engine, "dismiss_known_popups", lambda *a, **k: False)
    result = WorkflowReplayEngine(tmp_path).replay(path, cancel_event=cancel)
    assert result["cancelled"] is True
    key_down.assert_called_once_with("ctrl")
    fake.keyUp.assert_called_once_with("ctrl")


def test_schema_v2_records_throttled_mouse_move_as_distinct_action(tmp_path, monkeypatch):
    import json
    monkeypatch.setattr(workflow_engine, "_active_context", lambda: {})
    monkeypatch.setattr(workflow_engine, "_semantic_anchor_at", lambda *_args: {})
    recorder=WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    recorder._last_move=0
    recorder.record_control({"event":"mouse_move","x":0.1,"y":0.2})
    recorder._last_move=0
    recorder.record_control({"event":"mouse_move","x":0.3,"y":0.4})
    path=recorder.set_enabled(False)
    data=json.loads(path.read_text(encoding="utf-8"))
    assert data["schema_version"]==2
    assert [s["action"] for s in data["steps"]]==["mouse_move","mouse_move"]
    assert all(s["target"]["tier_order"]==["uia","dom","ocr","template","coords"] for s in data["steps"])
    assert all("verification" in s for s in data["steps"])


def test_text_recording_requires_explicit_opt_in_and_replay_opt_in(tmp_path, monkeypatch):
    import json,sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    monkeypatch.setattr(workflow_engine,"_active_context",lambda:{})
    monkeypatch.setattr(workflow_engine,"_focused_input_state",lambda:{"focused":True,"editable":True,"password":False})
    private=WorkflowRecorder(tmp_path/"private")
    private.set_enabled(True)
    private.record_control({"event":"text_input","text":"private"})
    assert private.set_enabled(False) is None
    recorder=WorkflowRecorder(tmp_path/"optin",allow_text_recording=True)
    recorder.set_enabled(True)
    recorder.record_control({"event":"text_input","text":"hello world"})
    path=recorder.set_enabled(False)
    data=json.loads(path.read_text(encoding="utf-8"))
    assert data["privacy"]["typed_text_recorded"] is True
    fake=SimpleNamespace(FAILSAFE=True,KEYBOARD_KEYS=set(),size=lambda:(100,100),write=Mock())
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(workflow_engine,"dismiss_known_popups",lambda *_:False)
    disabled=WorkflowReplayEngine(tmp_path/"optin").replay(path)
    assert disabled["executed"]==0 and any("disabled" in w for w in disabled["warnings"])
    enabled=WorkflowReplayEngine(tmp_path/"optin").replay(path,allow_text_replay=True)
    fake.write.assert_called_once_with("hello world",interval=0)


def test_schema_v1_workflow_remains_readable(tmp_path):
    import json
    path=tmp_path/"legacy.json"
    path.write_text(json.dumps({"schema_version":1,"coordinate_space":"normalized_0_to_1","steps":[{"action":"mouse_move","x":0.2,"y":0.3}]}),encoding="utf-8")
    assert WorkflowReplayEngine(tmp_path).replay(path,dry_run=True)["dry_run"] is True


def test_verification_failure_checkpoints_and_calls_human_hook(tmp_path,monkeypatch):
    import json,sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    path=tmp_path/"verify.json"
    path.write_text(json.dumps({"schema_version":2,"coordinate_space":"normalized_0_to_1","steps":[{"action":"mouse_down","x":0.5,"y":0.5,"verification":{"mode":"uia","anchor":{"name":"Save"},"timeout_seconds":0.01,"retry_timeout_seconds":0.01}}]}),encoding="utf-8")
    fake=SimpleNamespace(FAILSAFE=True,KEYBOARD_KEYS=set(),size=lambda:(100,100),click=Mock())
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(workflow_engine,"dismiss_known_popups",lambda *_:False)
    monkeypatch.setattr(workflow_engine,"resolve_target",lambda *a,**k:{"x":50,"y":50,"strategy":"coords","attempts":[]})
    monkeypatch.setattr(workflow_engine,"wait_for_anchor",lambda *a,**k:False)
    calls=[]
    result=WorkflowReplayEngine(tmp_path).replay(path,human_intervention_hook=lambda cp,msg:calls.append((cp,msg)))
    assert result["executed"]==0
    assert "paused" in result["warnings"][-1]
    assert (tmp_path/"workflow_checkpoint.json").exists()
    assert len(calls)==1


def test_replay_mouse_move_and_zero_delta_scroll_use_pointer_path(tmp_path,monkeypatch):
    import json,sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    path=tmp_path/"movement.json"
    path.write_text(json.dumps({"schema_version":2,"coordinate_space":"normalized_0_to_1","steps":[
        {"action":"mouse_move","x":0.1,"y":0.2,"delay_ms":0},
        {"action":"mouse_scroll","x":0.3,"y":0.4,"delta_x":0,"delta_y":0,"delay_ms":0}
    ]}),encoding="utf-8")
    fake=SimpleNamespace(FAILSAFE=True,KEYBOARD_KEYS=set(),size=lambda:(100,100),moveTo=Mock(),scroll=Mock())
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(workflow_engine,"resolve_target",lambda step,*a,**k:{"x":int(step["x"]*100),"y":int(step["y"]*100),"strategy":"coords","attempts":["coords"]})
    monkeypatch.setattr(workflow_engine,"dismiss_known_popups",lambda *_:False)
    result=WorkflowReplayEngine(tmp_path).replay(path)
    assert result["executed"]==2
    assert fake.moveTo.call_count==2
    fake.scroll.assert_not_called()


def test_schema_v2_replay_accepts_nested_target_only(tmp_path,monkeypatch):
    import json,sys
    from types import SimpleNamespace
    from unittest.mock import Mock
    path=tmp_path/"nested-target.json"
    path.write_text(json.dumps({"schema_version":2,"coordinate_space":"normalized_0_to_1","steps":[
        {"action":"mouse_move","target":{"x":0.4,"y":0.6,"tier_order":["uia","dom","ocr","template","coords"]}}
    ]}),encoding="utf-8")
    fake=SimpleNamespace(FAILSAFE=True,KEYBOARD_KEYS=set(),size=lambda:(100,100),moveTo=Mock())
    monkeypatch.setitem(sys.modules,"pyautogui",fake)
    monkeypatch.setattr(workflow_engine,"resolve_target",lambda step,*a,**k:{"x":40,"y":60,"strategy":"coords","attempts":[]})
    result=WorkflowReplayEngine(tmp_path).replay(path)
    assert result["executed"]==1
    fake.moveTo.assert_called_once_with(40,60)


def test_recorder_defaults_click_verification_to_uia_when_anchor_available(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_engine, "_active_context", lambda: {})
    anchor = {"name": "Save", "role": "Button", "automation_id": "saveButton",
              "uia_path": [{"role": "Window", "name": "Editor"},
                           {"role": "Button", "name": "Save", "automation_id": "saveButton"}]}
    monkeypatch.setattr(workflow_engine, "_semantic_anchor_at", lambda *_: anchor)
    recorder = WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    # set_enabled probes the physical display; override it afterwards because CI is headless.
    recorder._screen = {"width": 1000, "height": 800}
    recorder.record_control({"event": "mouse_down", "x": .5, "y": .5, "button": 0})
    step = recorder._steps[0]
    assert step["verification"]["mode"] == "uia"
    assert step["verification"]["anchor"]["uia_path"] == anchor["uia_path"]


def test_recorder_defaults_click_verification_to_screen_change_without_anchor(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_engine, "_active_context", lambda: {})
    monkeypatch.setattr(workflow_engine, "_semantic_anchor_at", lambda *_: {})
    recorder = WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    recorder.record_control({"event": "mouse_down", "x": .5, "y": .5, "button": 0})
    verification = recorder._steps[0]["verification"]
    assert verification["mode"] == "screen_changed"
    assert len(verification["region"]) == 4


def test_recorder_attaches_focused_uia_path_to_opt_in_text_input(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_engine, "_active_context", lambda: {})
    monkeypatch.setattr(workflow_engine, "_focused_input_state",
                        lambda: {"focused": True, "editable": True, "password": False})
    anchor = {"role": "Edit", "automation_id": "searchBox",
              "uia_path": [{"role": "Window", "name": "Browser"},
                           {"role": "Edit", "automation_id": "searchBox"}]}
    monkeypatch.setattr(workflow_engine, "_focused_control_anchor", lambda: anchor)
    recorder = WorkflowRecorder(tmp_path, allow_text_recording=True)
    recorder.set_enabled(True)
    recorder.record_control({"event": "text_input", "text": "search term"})
    step = recorder._steps[0]
    assert step["verification"]["mode"] == "uia"
    assert step["anchor"]["uia_path"] == anchor["uia_path"]


def test_recorder_verifies_non_modifier_keyboard_input_against_focused_control(tmp_path, monkeypatch):
    monkeypatch.setattr(workflow_engine, "_active_context", lambda: {})
    anchor = {"role": "Edit", "automation_id": "searchBox",
              "uia_path": [{"role": "Window", "name": "Browser"},
                           {"role": "Edit", "automation_id": "searchBox"}]}
    monkeypatch.setattr(workflow_engine, "_focused_control_anchor", lambda: anchor)
    recorder = WorkflowRecorder(tmp_path)
    recorder.set_enabled(True)
    recorder.record_control({"event": "key_down", "key": "enter"})
    step = recorder._steps[0]
    assert step["verification"]["mode"] == "uia"
    assert step["target"]["anchor"]["uia_path"] == anchor["uia_path"]
