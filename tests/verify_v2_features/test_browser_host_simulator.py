from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]


def test_browser_host_simulator_is_an_isolated_frontend_route():
    entry = (ROOT / "frontend/src/main.tsx").read_text(encoding="utf-8")
    component = (ROOT / "frontend/src/BrowserHostSimulator.tsx").read_text(encoding="utf-8")
    backend = (ROOT / "backend/main.py").read_text(encoding="utf-8")
    assert '"/host-simulator"' in entry
    assert "BrowserHostSimulator" in entry
    assert '@app.get("/host-simulator", include_in_schema=False)' in backend
    assert "return FileResponse(frontend_index)" in backend
    assert '"/ws/host/"+value.device_id' in component
    assert 'type:"auth",secret:value.agent_secret' in component
    assert 'type:"host_approved"' in component
    assert 'target.toBlob' in component


def test_browser_host_simulator_supports_control_audio_and_workflow_replay():
    component = (ROOT / "frontend/src/BrowserHostSimulator.tsx").read_text(encoding="utf-8")
    for contract in (
        'message.type==="control"',
        'message.type==="text"',
        'message.type==="audio_call_offer"',
        'message.type==="audio_call_ice"',
        'message.type==="workflow_run"',
        'step.action==="mouse_move"',
        'step.action==="text"',
        'type:"workflow_replay_status"',
        'type:"workflow_export_start"',
        'data-testid="sim-input"',
        'data-testid="alpha-count"',
    ):
        assert contract in component
    # Only text typed into the isolated browser sandbox is saved for visible replay.
    assert 'captureEvent({event:"text",text:value.slice(0,512)})' in component
    assert 'typed_text_recorded:steps.some(step=>step.action==="text")' in component
