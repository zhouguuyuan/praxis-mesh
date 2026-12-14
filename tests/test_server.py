"""Actual ASGI/temporary platform database, without models or production state."""
import json

import pytest
from fastapi.testclient import TestClient

from praxismesh.server import create_app


TOKEN = "local-test-only-token"
AUTH = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path / "state", token=TOKEN)
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=AUTH) as connection:
        yield connection


def test_token_required_and_never_returned_as_api_data(tmp_path):
    app = create_app(tmp_path / "state")
    assert len(app.state.access_token) >= 32
    with TestClient(app, base_url="http://127.0.0.1") as client:
        response = client.get("/api/capabilities")
        assert response.status_code == 401
        assert app.state.access_token not in response.text
        assert response.headers["www-authenticate"] == "Bearer"
        assert client.get("/api/capabilities?token=" + app.state.access_token).status_code == 401
        response = client.get("/api/capabilities", headers={"Authorization": "Bearer " + app.state.access_token})
        assert response.status_code == 200
        assert app.state.access_token not in response.text
        assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("headers", [
    {"Host": "attacker.invalid"},
    {"Origin": "https://attacker.invalid"},
    {"Origin": "null"},
    {"Origin": "http://127.0.0.1:9999"},
    {"Origin": "http://user@127.0.0.1:8765"},
])
def test_host_and_cross_origin_rejected_even_with_token(client, headers):
    assert client.get("/api/capabilities", headers=headers).status_code == 403


def test_same_origin_and_explicit_local_dev_origin(tmp_path, client):
    assert client.get("/api/capabilities", headers={"Origin": "http://127.0.0.1:8765"}).status_code == 200
    app = create_app(tmp_path / "state", token=TOKEN, allowed_origins=("http://localhost:5173",))
    with TestClient(app, base_url="http://127.0.0.1:8765", headers=AUTH) as dev:
        assert dev.get("/api/capabilities", headers={"Origin": "http://localhost:5173"}).status_code == 200
    with pytest.raises(ValueError, match="local"):
        create_app(allowed_origins=("https://external.invalid",))
    with pytest.raises(ValueError, match="must be nonempty"):
        create_app(token="")


def test_invalid_inputs_do_not_launch_or_import_sdk(client):
    assert client.post("/api/tasks/task-a/runs", json={"runtime": "fixture", "shell": "unexpected"}).status_code == 422
    assert client.post("/api/workspaces", json={"path": "/fixture", "kind": "unsupported"}).status_code == 422
    assert client.get("/api/events?workspace_id=x&after=-1").status_code == 422
    assert client.get("/api/events/stream?workspace_id=x&after=-1&once=true").status_code == 422
    assert client.get("/api/memory/search?workspace_id=x&q=").status_code == 422


def test_request_body_limit_applies_before_domain_execution(client):
    response = client.post("/api/workspaces", content=b"x" * (256 * 1024 + 1),
                           headers={"Content-Type": "application/json"})
    assert response.status_code == 413
    assert "256 KiB" in response.text


def test_unsupported_pty_returns_actionable_501_without_starting_process(client, tmp_path):
    import sys
    from praxismesh.runtime import ProcessRuntime, register_runtime, unregister_runtime

    def factory(home, **options):
        adapter = ProcessRuntime(home, executable=sys.executable)
        adapter.name = "fixture-no-pty"
        return adapter

    root = tmp_path / "non-pty-project"
    root.mkdir()
    workspace = client.post("/api/workspaces", json={"path": str(root)}).json()
    task = client.post("/api/tasks", json={"workspace_id": workspace["id"], "goal": "Explicitly unsupported terminal", "acceptance": ["Do not create processes"]}).json()
    register_runtime("fixture-no-pty", factory)
    try:
        response = client.post(f"/api/tasks/{task['id']}/runs", json={"runtime": "fixture-no-pty", "terminal": True})
        assert response.status_code == 501
        assert response.json()["code"] == "unsupported" and response.json()["automatic_retry"] is False
        assert "PTY" in response.json()["detail"]
        assert client.get(f"/api/tasks/{task['id']}/runs").json()["runs"] == []
    finally:
        unregister_runtime("fixture-no-pty")


def test_capabilities_do_not_claim_unconnected_features(client):
    capabilities = client.get("/api/capabilities").json()["capabilities"]
    assert capabilities["context"]["enabled"] is True
    assert capabilities["interactive_terminal"]["enabled"] is True
    assert "Task/Run" in capabilities["interactive_terminal"]["reason"]
    assert "plugin_management" in capabilities
    assert capabilities["automation_management"]["enabled"] is True
    runtimes = client.get("/api/runtimes").json()["runtimes"]
    assert runtimes
    assert len({row["id"] for row in runtimes}) == len(runtimes)
    assert all(row["id"] == row["runtime"] and row["available"] == row["installed"] for row in runtimes)
    assert all(row["capabilities"]["send"] is False for row in runtimes)


def test_workspace_task_scan_and_map_use_real_platform(client, tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "main.py").write_text("def greet():\n    return 'hello'\n")
    attached = client.post("/api/workspaces", json={"path": str(project), "kind": "persistent"})
    assert attached.status_code == 201, attached.text
    workspace_id = attached.json()["id"]
    assert client.get("/api/workspaces").json()["workspaces"][0]["id"] == workspace_id
    created = client.post("/api/tasks", json={"workspace_id": workspace_id, "goal": "Verify temporary project", "acceptance": ["Structural scan includes main.py"]})
    assert created.status_code == 201, created.text
    task = created.json()
    assert task["status"] != "succeeded"
    assert client.get("/api/tasks", params={"workspace_id": workspace_id}).json()["tasks"][0]["id"] == task["id"]
    assert client.get(f"/api/tasks/{task['id']}/runs").json() == {"runs": []}
    assert client.get(f"/api/workspaces/{workspace_id}/map").status_code == 404
    scanned = client.post(f"/api/workspaces/{workspace_id}/scan")
    assert scanned.status_code == 200, scanned.text
    assert scanned.json()["physical"]["files"][0]["path"] == "main.py"
    assert client.get(f"/api/workspaces/{workspace_id}/map").json() == scanned.json()
    assert sorted(path.name for path in project.iterdir()) == ["main.py"]


def test_completion_requires_waiting_task_and_exact_evidence(client, tmp_path):
    import sys
    from praxismesh.runtime import register_runtime, unregister_runtime
    from praxismesh.runtime.claude_code import ClaudeCodeRuntime

    class CompletionFixture(ClaudeCodeRuntime):
        name = "completion-fixture"

        def command(self, request):
            return [sys.executable, "-c", "import json; print(json.dumps({'type':'result','subtype':'success','is_error':False,'result':'fixture:test'}))"]

    root = tmp_path / "completion-project"
    root.mkdir()
    workspace = client.post("/api/workspaces", json={"path": str(root)}).json()
    task = client.post("/api/tasks", json={"workspace_id": workspace["id"], "goal": "Synthetic acceptance test",
                                          "acceptance": ["Selected result verified"]}).json()
    route = f"/api/tasks/{task['id']}/complete"
    assert client.post(route, json={"evidence": {"Selected result verified": "fixture:test"}}).status_code == 400
    register_runtime(CompletionFixture.name, lambda home, **options: CompletionFixture(home, executable=sys.executable))
    try:
        # Actual synthetic process and automatic Agent→Appointment→Execution, not fabricated leases/cleanup.
        ran = client.post(f"/api/tasks/{task['id']}/runs", json={"runtime": CompletionFixture.name})
        assert ran.status_code == 200 and ran.json()["status"] == "succeeded", ran.text
        history = client.get(f"/api/tasks/{task['id']}/executions").json()["executions"]
        assert history[0]["cleanup"] == "confirmed" and history[0]["run_id"] == ran.json()["id"]
        assert client.post(route, json={"evidence": {"Other criterion": "fixture:test"}}).status_code == 400
        accepted = client.post(route, json={"evidence": {"Selected result verified": "fixture:test"}})
        assert accepted.status_code == 200, accepted.text
        assert accepted.json()["status"] == "done"
    finally:
        unregister_runtime(CompletionFixture.name)


def test_public_events_sse_and_memory_preserve_task_privacy(client, tmp_path):
    from praxismesh.context import ContextEngine
    from praxismesh.core.store import Store

    project = tmp_path / "project"
    project.mkdir()
    workspace = client.post("/api/workspaces", json={"path": str(project)}).json()
    task = client.post("/api/tasks", json={"workspace_id": workspace["id"], "goal": "Check isolation", "acceptance": ["Private Task events stay private"]}).json()
    with Store(tmp_path / "state") as store:
        memory = ContextEngine(store)
        scope = memory.workspace_scope(workspace["id"])
        memory.write(scope, "shared knowledge", source="fixture:public")
        with store.transaction() as db:
            store.emit(db, "fixture.public", workspace_id=workspace["id"], payload={"text": "public"})
            store.emit(db, "fixture.private", workspace_id=workspace["id"], task_id=task["id"], payload={"text": "private"})
    query = {"workspace_id": workspace["id"]}
    public = client.get("/api/events", params=query).json()["events"]
    assert public and all(row["task_id"] is None for row in public)
    private = client.get("/api/events", params={**query, "task_id": task["id"]}).json()["events"]
    assert any(row["kind"] == "fixture.private" for row in private)
    streamed = client.get("/api/events/stream", params={**query, "once": "true"})
    assert streamed.status_code == 200
    frames = [json.loads(line.removeprefix("data: ")) for line in streamed.text.splitlines() if line.startswith("data: ")]
    assert frames == public
    assert "private" not in streamed.text
    records = client.get("/api/memory/search", params={**query, "q": "knowledge"}).json()["records"]
    assert records[0]["content"] == "shared knowledge"
    assert records[0]["instruction_priority"] == "data_only"
