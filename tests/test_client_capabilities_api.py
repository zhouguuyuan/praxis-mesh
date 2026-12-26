"""认证 API → 实际发现与既有 producer；只操作临时客户端目录。"""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from praxismesh.server import create_app

TOKEN = "client-capability-test-only"


@pytest.fixture
def client(tmp_path, monkeypatch):
    home = tmp_path / "user"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    with TestClient(create_app(tmp_path / "state", token=TOKEN), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer " + TOKEN}) as client:
        yield client, home


def test_auth_required_and_discovery_is_read_only(client):
    api, home = client
    assert api.get("/api/client-capabilities", headers={"Authorization": ""}).status_code == 401
    assert api.post("/api/client-integrations/install", json={"client": "codex", "scope": "user", "apply": True},
                    headers={"Authorization": ""}).status_code == 401
    value = api.get("/api/client-capabilities").json()
    assert value["skills"] == [] and value["client_loaded"] == "unverified"
    assert value["recommendations"][0]["id"] == "find-skills"
    assert not list(home.iterdir())


def test_pi_skill_api_does_not_require_a_runtime(client):
    api, home = client
    body = {"client": "pi", "scope": "user", "bundle": "platform", "apply": True}
    response = api.post("/api/client-integrations/install", json=body)
    assert response.status_code == 200 and response.json()["status"] == "installed"
    assert not (home / ".pi/agent/settings.json").exists()
    assert api.get("/api/client-capabilities").json()["skills"][0]["client"] == "pi"
    assert api.post("/api/client-integrations/uninstall", json=body).json()["status"] == "removed"


def test_project_preview_install_discover_uninstall(client, tmp_path):
    api, home = client
    project = tmp_path / "project"
    project.mkdir()
    response = api.post("/api/workspaces", json={"path": str(project)})
    assert response.status_code == 201, response.text
    workspace = response.json()["id"]
    body = {"client": "claude-code", "scope": "project", "workspace_id": workspace, "bundle": "skills"}
    plan = api.post("/api/client-integrations/install", json=body)
    assert plan.status_code == 200 and plan.json()["status"] == "planned"
    assert not (project / ".claude/skills").exists()
    installed = api.post("/api/client-integrations/install", json={**body, "apply": True})
    assert installed.status_code == 200 and installed.json()["status"] == "installed"
    assert not installed.json()["hook_registered"]
    assert not (project / ".claude/settings.local.json").exists()
    found = api.get("/api/client-capabilities", params={"workspace_id": workspace})
    assert found.status_code == 200
    assert found.json()["skills"][0]["name"] == "praxismesh-skills"
    assert not list(home.iterdir())
    removal = api.post("/api/client-integrations/uninstall", json=body)
    assert removal.json()["status"] == "planned"
    assert api.post("/api/client-integrations/uninstall", json={**body, "apply": True}).json()["status"] == "removed"
    assert api.get("/api/client-capabilities", params={"workspace_id": workspace}).json()["skills"] == []


def test_scope_and_apply_validation(client):
    api, _ = client
    assert api.post("/api/client-integrations/install", json={"client": "codex", "scope": "project"}).status_code == 422
    assert api.post("/api/client-integrations/install", json={"client": "codex", "scope": "user", "workspace_id": "wrong"}).status_code == 422
    assert api.post("/api/client-integrations/install", json={"client": "codex", "scope": "user", "apply": "true"}).status_code == 422
    assert api.post("/api/client-integrations/install", json={"client": "codex", "scope": "user", "client_home": "/arbitrary"}).status_code == 422
    assert api.get("/api/client-capabilities", params={"workspace_id": "missing"}).status_code == 400


def test_user_platform_hooks_keep_existing_settings_and_conflict(client):
    api, home = client
    settings = home / ".claude/settings.json"
    settings.parent.mkdir()
    original = {"permissions": {"deny": ["Bash(*)"]}, "env": {"TOKEN": "SYNTHETIC-PRIVATE"}}
    settings.write_text(json.dumps(original))
    body = {"client": "claude-code", "scope": "user", "bundle": "platform", "apply": True}
    result = api.post("/api/client-integrations/install", json=body)
    assert result.status_code == 200 and result.json()["hook_registered"]
    value = api.get("/api/client-capabilities")
    assert "SYNTHETIC-PRIVATE" not in value.text and "hook --client" not in value.text
    assert value.json()["hooks"][0]["event"] == "SessionStart"
    assert json.loads(settings.read_text())["permissions"] == original["permissions"]
    skill = home / ".claude/skills/praxismesh/SKILL.md"
    skill.write_text("user edits")
    conflict = api.post("/api/client-integrations/uninstall", json=body)
    assert conflict.status_code == 409 and skill.read_text() == "user edits"


def test_capability_flag(client):
    api, _ = client
    assert api.get("/api/capabilities").json()["capabilities"]["client_capabilities"]["enabled"]
