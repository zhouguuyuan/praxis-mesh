"""After stale HTTP update rejection, active memory/retrieval stay unchanged."""
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


def test_http_stale_replacement_is_rejected_and_current_revision_remains_editable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "state"
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        organization = platform.organization.create("Memory update endpoint", workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, "Specialist responsibility")
    with TestClient(create_app(home, token="memory-update-local-test"),
                    base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer memory-update-local-test"}) as client:
        path = f"/api/organizations/{organization.id}/memories"
        body = {"scope": "role", "owner_id": role.id, "kind": "instruction", "source": "human:original"}
        response = client.post(path, json={**body, "content": "Initial formal constraint"})
        assert response.status_code == 201, response.text
        original = response.json()
        response = client.post(path, json={**body, "content": "Current formal constraint", "source": "human:current",
                                          "supersedes": original["id"]})
        assert response.status_code == 201, response.text
        current = response.json()
        response = client.post(path, json={**body, "content": "Conflicting stale-page constraint",
                                          "supersedes": original["id"]})
        assert response.status_code == 400, response.text
        assert "invalid" in response.text or "superseded" in response.text
        response = client.get(path, params={"scope": "role", "owner_id": role.id})
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()["memories"]] == [current["id"]]
        response = client.post(path, json={**body, "content": "Revise from current version", "source": "human:next",
                                          "supersedes": current["id"]})
        assert response.status_code == 201, response.text
        newest = response.json()
    with Platform(home) as restarted:
        assert [memory.id for memory in restarted.organization.memories(organization.id, "role", role.id)] == [newest["id"]]
        assert restarted.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0] == 3
        assert restarted.store.connection.execute("SELECT count(*) FROM organization_memory_fts").fetchone()[0] == 3
