"""Actual plugin/scheduler services keep high-risk triggers blocked, without models."""
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from praxismesh.server import create_app


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "state", token="extension-test-only")
    with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer extension-test-only"}) as client:
        yield client


def test_real_plugin_install_profile_enable_disable_and_uninstall(client):
    pytest.importorskip("packaging")
    source = Path(__file__).resolve().parents[1] / "examples" / "plugin"
    installed = client.post("/api/plugins/install-directory", json={"path": str(source)})
    assert installed.status_code == 201, installed.text
    row = installed.json()
    plugin_id = row["id"]
    assert row["enabled"] is False
    listed = client.get("/api/plugins").json()
    assert listed["plugins"][0]["id"] == plugin_id
    assert listed["profile"] == "minimal"
    # Callers explicitly provide permissions; never auto-grant from manifest.
    assert client.post(f"/api/plugins/{plugin_id}/enable", json={}).status_code == 422
    enabled = client.post(f"/api/plugins/{plugin_id}/enable", json={"granted_permissions": row["manifest"]["permissions"]})
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["enabled"] is True
    assert client.post(f"/api/plugins/{plugin_id}/disable").json()["enabled"] is False
    assert client.get(f"/api/plugins/{plugin_id}/versions").json()["versions"][0]["version"] == row["version"]
    assert client.post(f"/api/plugins/{plugin_id}/version", json={"version": row["version"]}).status_code == 200
    assert client.post("/api/profile", json={"name": "minimal"}).json()["profile"] == "minimal"
    assert client.delete(f"/api/plugins/{plugin_id}").status_code == 200
    assert client.get("/api/plugins").json()["plugins"] == []


def test_plugin_github_requires_immutable_revision_before_network(client):
    response = client.post("/api/plugins/install-github", json={"repository": "example/example", "revision": "main"})
    assert response.status_code == 422


@pytest.mark.parametrize("subdirectory", ["../escape", "/absolute", "a//b", "a/./b"])
def test_github_subdirectory_rejected_before_network(client, monkeypatch, subdirectory):
    pytest.importorskip("packaging")
    def forbidden(*args, **kwargs):
        raise AssertionError("Unsafe subdirectories must not start downloads")
    monkeypatch.setattr("praxismesh.plugins.manager.fetch_github", forbidden)
    response = client.post("/api/plugins/install-github", json={"repository": "example/example", "revision": "a" * 40,
                                                               "subdirectory": subdirectory})
    assert response.status_code == 400
    assert response.json()["code"] == "invalid_subdirectory"


def test_automation_defaults_disabled_and_explicit_tick_preserves_authorization(client, tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    workspace_id = client.post("/api/workspaces", json={"path": str(root)}).json()["id"]
    body = {"id": "verify-job", "task": {"workspace_id": workspace_id, "goal": "Verify trigger boundaries", "acceptance": ["Native permissions retained"]},
            "run": {"runtime": "not-started-fixture"}, "risk": "high"}
    created = client.post("/api/automation/jobs", json=body)
    assert created.status_code == 201, created.text
    assert created.json()["enabled"] is False
    assert client.get("/api/automation/jobs", params={"workspace_id": workspace_id}).json()["jobs"][0]["id"] == body["id"]
    assert client.post("/api/automation/jobs/verify-job/manual", json={"request_id": "one"}).status_code == 400
    assert client.post("/api/automation/jobs/verify-job/state", json={"enabled": "true"}).status_code == 422
    assert client.post("/api/automation/jobs/verify-job/state", json={"enabled": True}).json()["enabled"] is True
    first = client.post("/api/automation/jobs/verify-job/manual", json={"request_id": "one"})
    second = client.post("/api/automation/jobs/verify-job/manual", json={"request_id": "one"})
    assert first.status_code == second.status_code == 202
    assert first.json()["id"] == second.json()["id"]
    consumed = client.post("/api/automation/tick").json()["triggers"]
    assert len(consumed) == 1
    assert consumed[0]["state"] == "blocked"
    assert consumed[0]["task_id"] is None
    assert consumed[0]["error"]["type"] == "business_authorization_required"
    assert client.post("/api/automation/tick").json()["triggers"] == []
    assert len(client.get("/api/automation/jobs/verify-job/triggers").json()["triggers"]) == 1
    assert client.get("/api/tasks", params={"workspace_id": workspace_id}).json()["tasks"] == []
    assert list(root.iterdir()) == []


def test_model_proposal_keeps_served_model_and_cost_unknown(client):
    response = client.post("/api/models/suggest", json={"deterministic": True})
    assert response.status_code == 200
    proposal = response.json()
    assert proposal["requirement"]["tier"] == "deterministic"
    assert proposal["served_model"] is None
    assert proposal["cost_usd"] is None
    assert proposal["matches"] == []
    assert client.post("/api/models/suggest", json={"complexity": "invalid"}).status_code == 422


def test_automation_config_cannot_import_callback_or_shell(client):
    assert client.post("/api/automation/jobs", json={"callback": "os.system", "command": "unexpected"}).status_code == 422
    assert client.post("/api/automation/tick?limit=0").status_code == 422
