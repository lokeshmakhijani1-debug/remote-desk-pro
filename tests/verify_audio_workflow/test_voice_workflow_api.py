"""Black-box acceptance tests for speech -> workflow -> persistence -> dry-run."""
import os
from pathlib import Path
import httpx
import pytest

BASE_URL=os.getenv("APP_BASE_URL","").rstrip("/")
TOKEN=os.getenv("VOICE_API_TOKEN","")
TRANSCRIBE=os.getenv("VOICE_TRANSCRIBE_PATH","/api/voice/transcribe")
COMPILE=os.getenv("VOICE_WORKFLOW_COMPILE_PATH","/api/voice/workflows/compile")
DRY_RUN=os.getenv("VOICE_WORKFLOW_DRY_RUN_PATH","/api/workflows/{workflow_id}/dry-run")

@pytest.fixture
def client():
    assert BASE_URL, "APP_BASE_URL is required"
    assert TOKEN, "VOICE_API_TOKEN is required"
    with httpx.Client(base_url=BASE_URL,headers={"Authorization":f"Bearer {TOKEN}"},timeout=90) as session:
        yield session

def test_voice_transcription_compilation_persistence_and_dry_run(client):
    audio_path=Path(os.getenv("AUDIO_FIXTURE","artifacts/audio/workflow_instruction.wav"))
    assert audio_path.is_file(), f"Missing synthetic audio: {audio_path}"
    with audio_path.open("rb") as audio:
        response=client.post(TRANSCRIBE,files={"audio":("workflow_instruction.wav",audio,"audio/wav")})
    assert response.status_code==200, f"Transcription endpoint {TRANSCRIBE} returned {response.status_code}: {response.text[:1000]}"
    transcript=str(response.json().get("transcript") or response.json().get("text") or "").strip()
    assert transcript, "Transcription response is empty"
    compiled_response=client.post(COMPILE,json={"transcript":transcript})
    assert compiled_response.status_code==200, f"Workflow compiler failed: {compiled_response.status_code} {compiled_response.text[:1000]}"
    payload=compiled_response.json()
    workflow=payload.get("workflow",payload)
    assert workflow.get("trigger"), "Workflow trigger is missing"
    assert isinstance(workflow.get("actions"),list) and workflow["actions"], "Workflow actions are empty"
    assert isinstance(workflow.get("nodes"),list) and workflow["nodes"], "Workflow nodes are empty"
    assert isinstance(workflow.get("edges"),list) and workflow["edges"], "Workflow edges are empty"
    workflow.setdefault("schema_version",1)
    workflow.setdefault("name","Voice workflow verification")
    if not workflow.get("steps"):
        pytest.fail("Compiled workflow has no backend-compatible validated steps; refusing to fabricate executable steps")
    saved=client.post("/api/workflows",json={"workflow":workflow,"description":"Synthetic voice workflow E2E","source_recording":audio_path.name})
    assert saved.status_code==200, f"Workflow persistence failed: {saved.status_code} {saved.text[:1000]}"
    workflow_id=saved.json().get("id")
    assert workflow_id is not None, "Save response has no workflow ID"
    listing=client.get("/api/workflows")
    assert listing.status_code==200, f"Workflow retrieval failed: {listing.status_code} {listing.text[:1000]}"
    assert any(item.get("id")==workflow_id for item in listing.json()), f"Workflow {workflow_id} not found in persisted library"
    device_id=os.getenv("VOICE_TEST_DEVICE_ID","")
    assert device_id, "VOICE_TEST_DEVICE_ID is required for the safe dry-run API"
    dry=client.post(DRY_RUN.format(workflow_id=workflow_id),json={"device_id":device_id,"dry_run":True})
    assert dry.status_code==200, f"Dry-run failed: {dry.status_code} {dry.text[:1000]}"
    result=dry.json()
    assert result.get("dry_run") is True or result.get("status") in {"validated","dry_run","success"}, f"No dry-run confirmation: {result}"
    print({"transcript":transcript,"workflow_id":workflow_id,"persisted":True,"dry_run":result})
