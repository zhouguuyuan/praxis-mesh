"""HTTP 过期记忆更新拒绝后，当前有效版本与检索结果保持不变。"""
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


def test_http_stale_replacement_is_rejected_and_current_revision_remains_editable(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "state"
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        organization = platform.organization.create("记忆更新入口", workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, "专业职责")
    with TestClient(create_app(home, token="memory-update-local-test"),
                    base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer memory-update-local-test"}) as client:
        path = f"/api/organizations/{organization.id}/memories"
        body = {"scope": "role", "owner_id": role.id, "kind": "instruction", "source": "human:original"}
        response = client.post(path, json={**body, "content": "最初的正式约束"})
        assert response.status_code == 201, response.text
        original = response.json()
        response = client.post(path, json={**body, "content": "当前正式约束", "source": "human:current",
                                          "supersedes": original["id"]})
        assert response.status_code == 201, response.text
        current = response.json()
        response = client.post(path, json={**body, "content": "来自过期页面的冲突约束",
                                          "supersedes": original["id"]})
        assert response.status_code == 400, response.text
        assert "已失效" in response.text or "已被替代" in response.text
        response = client.get(path, params={"scope": "role", "owner_id": role.id})
        assert response.status_code == 200, response.text
        assert [row["id"] for row in response.json()["memories"]] == [current["id"]]
        response = client.post(path, json={**body, "content": "根据当前版本继续修订", "source": "human:next",
                                          "supersedes": current["id"]})
        assert response.status_code == 201, response.text
        newest = response.json()
    with Platform(home) as restarted:
        assert [memory.id for memory in restarted.organization.memories(organization.id, "role", role.id)] == [newest["id"]]
        assert restarted.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0] == 3
        assert restarted.store.connection.execute("SELECT count(*) FROM organization_memory_fts").fetchone()[0] == 3
