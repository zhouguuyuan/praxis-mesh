"""HTTP 身份恢复不能重新激活已归档组织或已回收工作环境。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.mark.parametrize("retired", ["organization", "workspace"])
def test_http_recovery_rejects_retired_scope_without_changing_identity(tmp_path, retired):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "state"
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        org = platform.organization.create("保留历史，停止接纳工作", workspace_id=workspace.id)
        agent = platform.organization.register(org.id, workspace.id, "manual")
        platform.organization.close_agent(agent.id)
        if retired == "organization":
            platform.organization_evolution.archive(org.id)
        else:
            platform.workspaces.set_status(workspace.id, "idle")
            platform.workspaces.recycle(workspace.id, dry_run=False)
        before = platform.organization.get_agent(agent.id)

    token = "recovery-evolution-fixture"
    with TestClient(create_app(home, token=token), base_url="http://127.0.0.1:8765",
                    headers={"Authorization": "Bearer " + token}) as client:
        response = client.post(f"/api/agents/{agent.id}/recover")
        assert response.status_code == 400, response.text
        assert "已归档" in response.text if retired == "organization" else "已回收" in response.text

    with Platform(home) as platform:
        assert platform.organization.get_agent(agent.id) == before
        assert platform.organization.snapshot(org.id)["appointments"] == []
        assert platform.organization.agents(org.id) == [before]
        assert project.is_dir()
