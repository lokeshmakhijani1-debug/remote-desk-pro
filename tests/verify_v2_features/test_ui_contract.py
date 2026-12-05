from pathlib import Path

def test_workflow_library_has_a_dedicated_per_item_play_action():
    source = Path("frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "savedWorkflows.map(item=>" in source
    assert 'aria-label="Play workflow"' in source or '"Play"' in source
    assert "runSavedWorkflow(item.id)" in source
    assert '"/api/workflows/"+id+"/run"' in source
    assert "workflow_replay_status" in source
    assert "setWorkflowMessage(detail)" in source

def test_audio_call_uses_authenticated_viewer_socket_and_cleans_up_tracks():
    source = Path("frontend/src/App.tsx").read_text(encoding="utf-8")
    assert 'type:"audio_call_offer"' in source
    assert 'type:"audio_call_answer"' in source
    assert 'type:"audio_call_ice"' in source
    assert 'type:"audio_call_hangup"' in source
    assert "viewerSocketAuthenticated.current" in source
    assert "localAudioRef.current?.getTracks().forEach(track=>track.stop())" in source
