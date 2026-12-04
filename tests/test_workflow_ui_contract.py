from pathlib import Path


def test_workflow_history_exposes_save_publish_unpublish_delete_and_recording_conversion():
    source = Path("frontend/src/App.tsx").read_text(encoding="utf-8")
    for marker in ("saveSelectedWorkflow", "publishSavedWorkflow", "unpublishSavedWorkflow",
                   "deleteSavedWorkflow", "recording_convert_workflow", "Convert to Workflow",
                   "workflow_export_start", "workflow_export_chunk", "workflow_export_end", "Replay Latest on Host", "runSavedWorkflow", "/run", "Converting…", "Workflow saved. Your Workflow Library has been refreshed."):
        assert marker in source


def test_converted_workflow_has_success_toast_and_mobile_run_workflow_action():
    source = Path("frontend/src/App.tsx").read_text(encoding="utf-8")
    assert "setConvertedWorkflowId(result.id)" in source
    assert "Workflow saved successfully" in source
    assert "Run Workflow" in source
    assert "runSavedWorkflow(convertedWorkflowId)" in source
