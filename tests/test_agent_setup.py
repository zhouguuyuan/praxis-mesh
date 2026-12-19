"""使用临时用户和真实客户端文件，不启动模型。"""

import json
import tomllib
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from praxismesh import client_install
from praxismesh.server import create_app


@pytest.fixture
def setup(tmp_path, monkeypatch):
    root = tmp_path / "home"
    root.mkdir()
    monkeypatch.setenv("HOME", str(root))
    for key in ("CODEX_HOME", "CLAUDE_CONFIG_DIR"):
        monkeypatch.delenv(key, raising=False)
    dsh = tmp_path / "dsh/lib/bin.js"
    dsh.parent.mkdir(parents=True)
    dsh.touch(mode=0o700)
    (dsh.parent.parent / "package.json").write_text('{"name":"@deepseek-ai/dsh","bin":{"dsh":"lib/bin.js"}}')
    monkeypatch.setattr(
        "praxismesh.runtime._local_executable", lambda name: str(dsh) if name == "dsh" else "/bin/true"
    )
    project = tmp_path / "project"
    project.mkdir()
    with TestClient(
        create_app(tmp_path / "instance", token="agent-setup-test"),
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer agent-setup-test"},
    ) as api:
        workspace = api.post("/api/workspaces", json={"path": str(project)}).json()["id"]
        yield api, root, workspace


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_deploy_and_revert(setup, client):
    api, root, workspace = setup
    claude = client == "claude-code"
    base = root / (".claude" if claude else ".agents")
    path = root / (".claude.json" if claude else ".codex/config.toml")
    path.parent.mkdir(exist_ok=True)
    path.write_text('{"keep":"secret"}' if claude else '# 保留注释\nmodel="secret"\n')

    def read():
        return (json.loads if claude else tomllib.loads)(path.read_text())

    original = read()
    assert any(a["client"] == client for a in api.get("/api/agent-setup").json()["agents"])
    payload = {"client": client, "workspace_id": workspace}
    install = "/api/agent-setup/install"
    assert api.post(install, json={"client": client}).status_code == 422
    assert api.post(install, json=payload | {"apply": "true"}).status_code == 422
    assert api.post(install, json=payload | {"path": "/tmp"}).status_code == 422
    assert api.post(install, json=payload).json()["status"] == "planned"
    assert not base.exists() and read() == original
    payload["apply"] = True
    response = api.post(install, json=payload)
    assert response.status_code == 200, response.text
    assert "secret" not in response.text
    assert Path(response.json()["settings_backups"][0]).stat().st_mode & 0o777 == 0o600
    assert api.post(install, json=payload).json()["status"] == "unchanged"
    assert len(list((base / "skills").glob("*/SKILL.md"))) == 2
    server = read()["mcpServers" if claude else "mcp_servers"]["praxismesh"]
    assert server["args"][-3:] == ["mcp", "--workspace-id", workspace]
    settings = base / "settings.json"
    if claude:
        current = json.loads(settings.read_text())
        assert len(current["hooks"]["SessionStart"]) == 1
        settings.write_text(json.dumps(current | {"model": "user"}))
    else:
        path.write_text(path.read_text() + "\n[untouched]\nvalue=1\n")
        original["untouched"] = {"value": 1}
    assert api.post("/api/agent-setup/uninstall", json=payload).json()["status"] == "removed"
    assert not list((base / "skills").glob("*/SKILL.md"))
    assert read() == original
    if claude:
        assert json.loads(settings.read_text()) == {"model": "user"}
    else:
        assert "# 保留注释" in path.read_text()


def test_bootstrap_and_drift(setup):
    api, root, workspace = setup
    client_install.install_discovered_skills(["claude-code"], root.parent / "instance")
    payload = {"client": "claude-code", "apply": True, "workspace_id": workspace}
    path = root / ".claude.json"
    path.write_text('{"mcpServers":{"praxismesh":{}}}')
    assert api.post("/api/agent-setup/install", json=payload).status_code == 409
    assert not (root / ".claude/settings.json").exists()
    path.write_text("{}")
    assert api.post("/api/agent-setup/install", json=payload).status_code == 200
    owned = path.read_text()
    path.write_text("{}")
    assert api.post("/api/agent-setup/uninstall", json=payload).status_code == 409
    path.write_text(owned)
    assert api.post("/api/agent-setup/uninstall", json=payload).status_code == 200
    assert len(list((root / ".claude/skills").glob("*/SKILL.md"))) == 2
    assert not (root / ".claude/settings.json").exists()


def test_compensation(setup, monkeypatch):
    api, root, workspace = setup
    replace = client_install._replace

    def fail(path, old, new):
        if path.name == ".claude.json":
            raise OSError("测试写入失败")
        replace(path, old, new)

    monkeypatch.setattr(client_install, "_replace", fail)
    response = api.post(
        "/api/agent-setup/install", json={"client": "claude-code", "apply": True, "workspace_id": workspace}
    )
    assert response.status_code == 409 and "补偿恢复" in response.text
    assert not list(root.rglob("SKILL.md")) and not (root / ".claude/settings.json").exists()


def test_generated_mcp_launches_readonly_workspace(setup):
    import asyncio

    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    api, root, workspace = setup
    response = api.post(
        "/api/agent-setup/install", json={"client": "codex", "apply": True, "workspace_id": workspace}
    )
    assert response.status_code == 200, response.text
    server = tomllib.loads((root / ".codex/config.toml").read_text())["mcp_servers"]["praxismesh"]

    async def check():
        async with (
            asyncio.timeout(15),
            stdio_client(StdioServerParameters(**server)) as (read, write),
            ClientSession(read, write) as session,
        ):
            await session.initialize()
            result = await session.call_tool("workspace_get", {})
            assert not result.isError and result.structuredContent["id"] == workspace
            assert "task_run" not in {tool.name for tool in (await session.list_tools()).tools}

    asyncio.run(check())


def test_shared_skills_only(setup):
    api, root, _ = setup
    payload = {"client": "dsh", "apply": True}
    assert api.post("/api/agent-setup/install", json=payload).status_code == 200
    assert len(list((root / ".agents/skills").glob("*/SKILL.md"))) == 2
    assert not (root / ".codex").exists() and not (root / ".claude").exists()
    assert api.post("/api/agent-setup/uninstall", json=payload).status_code == 200
