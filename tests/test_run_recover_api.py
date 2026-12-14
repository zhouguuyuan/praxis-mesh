"""Explicit orphan-Run HTTP recovery with temporary databases, without native processes/models."""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app

TOKEN = "recover-test-only"
HEADERS = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def orphan(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, "Orphan run", acceptance=("Caller independently verified",))
        other = api.tasks.create(workspace.id, "Another task", acceptance=("Isolation",))
        # Simulate host crash: database remains pending, but this service owns no Run handle.
        run = api.tasks.create_run(task.id, "fixture")
        yield api.store.home, task, other, run


def client_for(home):
    return TestClient(create_app(home, token=TOKEN), base_url="http://127.0.0.1")


def test_requires_auth_explicit_attestation_and_task_scope(orphan):
    home, task, other, run = orphan
    path = f"/api/tasks/{task.id}/runs/{run.id}/recover"
    with client_for(home) as client:
        assert client.post(path, json={"owner_stopped": True}).status_code == 401
        for body in ({}, {"owner_stopped": False}, {"owner_stopped": "true"}, {"owner_stopped": True, "x": 1}):
            assert client.post(path, json=body, headers=HEADERS).status_code == 422
        response = client.post(f"/api/tasks/{other.id}/runs/{run.id}/recover",
                               json={"owner_stopped": True}, headers=HEADERS)
        assert response.status_code == 403
    with Platform(home) as api:
        assert api.tasks.get_run(run.id).status == "pending"


def test_marks_unknown_without_replay_and_refuses_second_recover(orphan):
    home, task, _, run = orphan
    path = f"/api/tasks/{task.id}/runs/{run.id}/recover"
    with client_for(home) as client:
        response = client.post(path, json={"owner_stopped": True}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "unknown" and body["process_exit_code"] is None
        assert body["result"]["authority"] == "caller_attestation"
        assert body["result"]["native_cleanup"] == "unknown" and body["result"]["automatic_replay"] is False
        assert client.post(path, json={"owner_stopped": True}, headers=HEADERS).status_code == 400
    with Platform(home) as api:
        assert api.tasks.get(task.id).status == "unknown"
        assert len(api.tasks.runs(task.id)) == 1
