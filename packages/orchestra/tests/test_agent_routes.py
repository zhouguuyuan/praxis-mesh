"""本机接入 API 使用合成实例、隔离用户目录，不执行真实 CLI。"""

import asyncio
import json
from pathlib import Path

import httpx
import pytest
import tomlkit
from orchestra import agent_routes, client_settings, service
from orchestra.app import create_app
from orchestra.config import GatewayConfig


@pytest.fixture
def instance(registered_service, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    for key in ("SSH_CONNECTION", "CLAUDE_CONFIG_DIR", "CODEX_HOME"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(agent_routes, "_detected", lambda: {"claude-code", "codex", "dsh"})
    config = Path(registered_service["config"])
    config.write_text("""settings: {env_file: ''}
providers:
  p:
    adapter: anthropic
    protocols: {responses: 'https://responses.invalid'}
    base_url: https://provider.invalid
    api_key_env: TEST_KEY
    cache_domain: p
    billing: plan
    models:
      m: {capabilities: [tool_calling], context: 1000}
model_aliases:
  agentos-superior: [p/m]
  agentos-subordinate: [p/m]
""")
    cfg = GatewayConfig.load(config)
    app = create_app(cfg, tmp_path / "ledger")
    origin = "http://127.0.0.1:18931"

    async def call(body=None, source=origin):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=origin) as api:
            if body is None:
                return await api.get("/admin/agent-routes")
            return await api.post("/admin/agent-routes", json=body, headers={"Origin": source})

    return lambda *args: asyncio.run(call(*args)), config.parent, registered_service


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_routes(instance, tmp_path, client):
    api, home, state = instance
    claude = client == "claude-code"
    path = tmp_path / (".claude/settings.json" if claude else ".codex/config.toml")
    path.parent.mkdir()
    text = '{"env":{"ANTHROPIC_API_KEY":"private-value"}}' if claude else '# keep\nmodel="private-value"\n'
    path.write_text(text)
    body = {"client": client, "remove": False, "apply": False}
    assert api(body, "https://example.invalid").status_code == 403
    assert api(body | {"path": "untrusted"}).status_code == 422
    assert api(body | {"apply": 1}).status_code == 422
    agents = api().json()["agents"]
    assert any(a["client"] == client and a["ready"] for a in agents)
    assert not next(a for a in agents if a["client"] == "dsh")["supported"]
    preview = api(body)
    assert preview.status_code == 200 and preview.json()["status"] == "planned", preview.text
    assert path.read_text() == text and not (home / "backups").exists()
    body["apply"] = True
    response = api(body)
    assert response.status_code == 200, response.text
    assert "private-value" not in response.text
    backup = Path(response.json()["backup"])
    assert backup.read_text() == text and backup.stat().st_mode & 0o777 == 0o600
    assert api(body).json()["changed"] is False
    if claude:
        doc = json.loads(path.read_text())
        assert doc["env"]["ANTHROPIC_BASE_URL"] == "http://127.0.0.1:18931"
        path.write_text(json.dumps(doc | {"hooks": {"SessionStart": []}}))
    else:
        doc = tomlkit.parse(path.read_text())
        assert doc["model_provider"] == "orchestra" and doc["model"] == "agentos-superior"
        assert doc["model_providers"]["orchestra"]["base_url"] == "http://127.0.0.1:18931/v1"
        path.write_text(path.read_text() + '\n[mcp_servers.praxismesh]\ncommand="python"\n')
    current = path.read_text()
    body["remove"] = True
    path.write_text(current.replace("18931", "18932"))
    assert api(body).status_code == 409
    assert "18932" in path.read_text()
    path.write_text(current)
    assert api(body).json()["status"] == "removed"
    if claude:
        assert json.loads(path.read_text()) == json.loads(text) | {"hooks": {"SessionStart": []}}
        assert client_settings.sync_claude_settings(home, state)["reason"] == "user_unbound"
    else:
        assert "# keep" in path.read_text()
        assert tomlkit.parse(path.read_text()).unwrap() == {
            "model": "private-value",
            "mcp_servers": {"praxismesh": {"command": "python"}},
        }


def test_mode_guards_and_fresh_file(instance, tmp_path):
    api, home, state = instance
    body = {"client": "codex", "apply": True, "remove": False}
    path = tmp_path / ".codex/config.toml"
    for mode in ("service-only", "manual"):
        (home / "service.json").write_text(json.dumps(state | {"deployment": {"mode": mode}}))
        assert client_settings.sync_claude_settings(home, service._state(home))["status"] == "skipped"
        if mode == "service-only":
            assert api(body).status_code == 409 and not path.exists()
    assert api(body).status_code == 200
    assert api(body | {"remove": True}).status_code == 200
    assert not path.exists()
    path.write_text('[model_providers.orchestra]\nname="custom"\n')
    assert api(body).status_code == 409
    assert "custom" in path.read_text()
