import pytest
from datetime import datetime, timezone
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import StaticPool

from backend import main
from backend.database import Base, User, SavedWorkflow, CommunityWorkflow, Device
from backend.security import hash_secret, issue_token


@pytest.fixture()
def workflow_client():
    engine = create_engine("sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    Base.metadata.create_all(engine)
    Session = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)
    with Session() as db:
        owner = User(email="workflow-owner@example.test", password_hash=hash_secret("not-a-real-password"), role="admin")
        other = User(email="workflow-other@example.test", password_hash=hash_secret("not-a-real-password"), role="technician")
        db.add_all([owner, other]); db.commit(); db.refresh(owner); db.refresh(other)
        owner_token, other_token, owner_id = issue_token(str(owner.id), owner.role), issue_token(str(other.id), other.role), owner.id
    def override_db():
        with Session() as db:
            yield db
    main.app.dependency_overrides[main.db_session] = override_db
    try:
        with TestClient(main.app) as client:
            yield client, owner_token, other_token, Session, owner_id
    finally:
        main.app.dependency_overrides.pop(main.db_session, None)
        Base.metadata.drop_all(engine)
        engine.dispose()


def workflow():
    return {"schema_version": 1, "coordinate_space": "normalized_0_to_1", "name": "Recorded workflow",
            "tags": ["support"], "notes": "safe notes",
            "steps": [{"action": "mouse_down", "x": 0.5, "y": 0.5, "delay_ms": 0}],
            "privacy": {"typed_text_recorded": False, "clipboard_recorded": False, "local_only": True}}


def test_saved_workflow_owner_scope_and_lifecycle(workflow_client):
    client, owner, other, Session, owner_id = workflow_client
    created = client.post("/api/workflows", headers={"Authorization": "Bearer " + owner},
                          json={"workflow": workflow(), "source_recording": "session_example.mp4"})
    assert created.status_code == 200
    workflow_id = created.json()["id"]
    listed = client.get("/api/workflows", headers={"Authorization": "Bearer " + owner})
    assert listed.status_code == 200 and listed.json()[0]["id"] == workflow_id
    assert listed.json()[0]["is_public"] is False
    assert client.get("/api/workflows", headers={"Authorization": "Bearer " + other}).json() == []
    assert client.delete(f"/api/workflows/{workflow_id}", headers={"Authorization": "Bearer " + other}).status_code == 404
    published = client.post(f"/api/workflows/{workflow_id}/publish", headers={"Authorization": "Bearer " + owner}, json={})
    assert published.status_code == 200 and published.json()["is_public"] is True
    with Session() as db:
        assert db.scalar(select(CommunityWorkflow).where(CommunityWorkflow.owner_id == owner_id)) is not None
    unpublish = client.post(f"/api/workflows/{workflow_id}/unpublish", headers={"Authorization": "Bearer " + owner}, json={})
    assert unpublish.status_code == 200 and unpublish.json()["is_public"] is False
    with Session() as db:
        assert db.scalar(select(CommunityWorkflow).where(CommunityWorkflow.owner_id == owner_id)) is None
    assert client.delete(f"/api/workflows/{workflow_id}", headers={"Authorization": "Bearer " + owner}).json()["deleted"] is True


def test_saved_workflow_rejects_sensitive_payloads_and_requires_auth(workflow_client):
    client, owner, _, Session, _ = workflow_client
    assert client.get("/api/workflows").status_code == 401
    bad = workflow(); bad["steps"][0]["typed_text"] = "must-never-persist"
    assert client.post("/api/workflows", headers={"Authorization": "Bearer " + owner},
                       json={"workflow": bad}).status_code == 422
    with Session() as db:
        assert db.scalar(select(SavedWorkflow)) is None


def test_saved_workflow_rejects_unsupported_actions(workflow_client):
    client, owner, _, _, _ = workflow_client
    bad = workflow(); bad["steps"] = [{"action": "type_text", "text": "sensitive"}]
    assert client.post("/api/workflows", headers={"Authorization": "Bearer " + owner},
                       json={"workflow": bad}).status_code == 422


def test_saved_workflow_rejects_printable_keyboard_actions(workflow_client):
    client, owner, _, _, _ = workflow_client
    bad = workflow()
    bad["steps"] = [{"action": "key_down", "key": "a", "delay_ms": 0}]
    response = client.post("/api/workflows", headers={"Authorization": "Bearer " + owner},
                           json={"workflow": bad})
    assert response.status_code == 422



def test_saved_workflow_run_dispatches_only_to_owner_approved_host(workflow_client, monkeypatch):
    client, owner, other, Session, owner_id = workflow_client
    created = client.post("/api/workflows", headers={"Authorization": "Bearer " + owner},
                          json={"workflow": workflow()})
    workflow_id = created.json()["id"]
    device_id = "ABC123456"
    with Session() as db:
        db.add(Device(device_id=device_id, owner_id=owner_id, name="Test host",
                      secret_hash=hash_secret("device-secret-placeholder"),
                      password_hash=hash_secret("dynamic-password"),
                      password_expires_at=datetime.now(timezone.utc)))
        db.commit()

    class FakeHost:
        def __init__(self): self.messages = []
        async def send_json(self, payload): self.messages.append(payload)

    fake_host = FakeHost()
    with Session() as db:
        readonly = User(email="workflow-readonly@example.test",
                        password_hash=hash_secret("not-a-real-password"), role="read_only")
        db.add(readonly); db.commit(); db.refresh(readonly)
        readonly_token = issue_token(str(readonly.id), readonly.role)
    monkeypatch.setitem(main.hub.hosts, device_id, fake_host)
    main.hub.approved.add(device_id)
    fake_viewer = object()
    main.hub.viewers[device_id] = {fake_viewer}
    main.hub.viewer_owners[device_id] = {fake_viewer: owner_id}
    try:
        denied = client.post(f"/api/workflows/{workflow_id}/run",
                             headers={"Authorization": "Bearer " + other},
                             json={"device_id": device_id})
        assert denied.status_code == 404
        readonly_denied = client.post(f"/api/workflows/{workflow_id}/run",
                                      headers={"Authorization": "Bearer " + readonly_token},
                                      json={"device_id": device_id})
        assert readonly_denied.status_code == 403
        response = client.post(f"/api/workflows/{workflow_id}/run",
                               headers={"Authorization": "Bearer " + owner},
                               json={"device_id": device_id})
        assert response.status_code == 200
        assert fake_host.messages[0]["type"] == "workflow_run"
        assert fake_host.messages[0]["workflow_id"] == workflow_id
        assert fake_host.messages[0]["workflow"]["schema_version"] == 1
    finally:
        main.hub.approved.discard(device_id)
        main.hub.viewers.pop(device_id, None)
        main.hub.viewer_owners.pop(device_id, None)
        main.hub.hosts.pop(device_id, None)


def test_hub_approval_is_bound_to_the_active_authenticated_viewer_socket():
    hub = main.Hub()
    viewer = object()
    hub.approved.add("shared-host")
    hub.viewers["shared-host"] = {viewer}
    hub.viewer_owners["shared-host"] = {viewer: 41}
    assert hub.is_viewer_approved("shared-host", 41)
    assert not hub.is_viewer_approved("shared-host", 42)
    hub.viewers["shared-host"].clear()
    assert not hub.is_viewer_approved("shared-host", 41)
