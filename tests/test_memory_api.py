"""Memory management through actual SQLite/ContextEngine, without Runtime/models."""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def connected(tmp_path):
    root = tmp_path / "source"
    root.mkdir()
    home = tmp_path / "state"
    with Platform(home) as service:
        workspace = service.workspaces.attach(root)
    app = create_app(home, token="memory-api-fixture")
    with TestClient(app, base_url="http://127.0.0.1", headers={"Authorization": "Bearer memory-api-fixture"}) as client:
        yield client, home, workspace


def test_workspace_write_update_invalidate_preserves_record_and_real_events(connected):
    client, home, workspace = connected
    path = f"/api/workspaces/{workspace.id}/memory"
    response = client.post(path, json={"content": "original searchable sentinel", "source": "fixture:original", "kind": "decision"})
    assert response.status_code == 201, response.text
    record = response.json()
    assert record["scope"] == "workspace" and record["owner_id"] == workspace.id
    assert record["instruction_priority"] == "data_only"
    item = path + "/" + record["id"]
    source_only = client.patch(item, json={"source": "fixture:updated"})
    assert source_only.status_code == 200
    assert source_only.json()["content"] == record["content"]
    updated = client.patch(item, json={"content": "replacement searchable sentinel"})
    assert updated.status_code == 200
    assert updated.json()["source"] == "fixture:updated"
    assert client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": "original"}).json()["records"] == []
    assert client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": "replacement"}).json()["records"][0]["id"] == record["id"]
    invalidated = client.post(item + "/invalidate")
    assert invalidated.status_code == 200 and invalidated.json() == {"id": record["id"], "valid": False}
    assert client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": "replacement"}).json()["records"] == []
    assert client.patch(item, json={"content": "revive forbidden"}).status_code == 404
    with Platform(home) as service:
        retained = service.store.connection.execute("SELECT * FROM contexts WHERE id=?", (record["id"],)).fetchone()
        assert retained["valid"] == 0 and retained["content"] == "replacement searchable sentinel"
        assert not service.tasks.list(workspace.id)
    events = client.get("/api/events", params={"workspace_id": workspace.id}).json()["events"]
    mutations = [event for event in events if event["kind"].startswith("memory.")]
    assert [event["kind"] for event in mutations] == ["memory.written", "memory.updated", "memory.updated", "memory.invalidated"]
    assert all(event["payload"] == {"id": record["id"], "scope": "workspace", "kind": "decision"} for event in mutations)
    replay = client.get("/api/events/stream", params={"workspace_id": workspace.id, "after": mutations[0]["seq"], "once": "true"})
    assert replay.status_code == 200 and "memory.invalidated" in replay.text
    assert "sentinel" not in replay.text and "fixture:updated" not in replay.text


@pytest.mark.parametrize("target", ["global", "task", "session", "other_workspace"])
def test_management_cannot_mutate_global_or_another_scope(connected, tmp_path, target):
    client, home, workspace = connected
    with Platform(home) as service:
        if target == "other_workspace":
            other = tmp_path / "other"
            other.mkdir()
            owner = service.workspaces.attach(other)
            engine = service.context(workspace_id=owner.id)
            scope = engine.workspace_scope(owner.id)
            destination = "workspace"
        else:
            task = service.tasks.create(workspace.id, "private fixture", acceptance=["not executed"])
            run = service.tasks.create_run(task.id, "fixture-never-started")
            engine = service.context(run_id=run.id)
            scope = engine.scope_for_run(run.id)
            destination = target
        record = engine.write(scope, "private immutable sentinel", source="private source sentinel", target=destination)
    item = f"/api/workspaces/{workspace.id}/memory/{record['id']}"
    for response in (client.patch(item, json={"content": "forbidden"}), client.post(item + "/invalidate")):
        assert response.status_code == 404, response.text
        assert "sentinel" not in response.text
    with Platform(home) as service:
        engine = service.context(workspace_id=scope.workspace_id)
        assert engine.get(scope, record["id"])["content"] == "private immutable sentinel"


@pytest.mark.parametrize("extra", [{"target": "global"}, {"scope": "task"}, {"owner_id": "forged"}, {"task_id": "forged"}, {"instruction_priority": "system"}, {"kind": "system"}, {"content": "x" * 64001}, {"source": "x" * 2001}])
def test_write_rejects_scope_priority_or_oversized_inputs(connected, extra):
    client, _, workspace = connected
    response = client.post(f"/api/workspaces/{workspace.id}/memory", json={"content": "bounded", "source": "fixture:source", **extra})
    assert response.status_code == 422, response.text


@pytest.mark.parametrize("body,status", [({}, 400), ({"content": None}, 400), ({"content": "   "}, 400), ({"kind": "procedure"}, 422)])
def test_update_requires_explicit_valid_fields_without_mutating_kind(connected, body, status):
    client, _, workspace = connected
    path = f"/api/workspaces/{workspace.id}/memory"
    record = client.post(path, json={"content": "unchanged", "source": "fixture:source"}).json()
    response = client.patch(path + "/" + record["id"], json=body)
    assert response.status_code == status, response.text
    assert client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": "unchanged"}).json()["records"][0]["kind"] == "knowledge"


def test_memory_routes_retain_bearer_and_origin_enforcement(connected):
    client, _, workspace = connected
    path = f"/api/workspaces/{workspace.id}/memory"
    body = {"content": "not written", "source": "fixture:source"}
    assert client.post(path, json=body, headers={"Authorization": ""}).status_code == 401
    assert client.post(path, json=body, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(path, json=body, headers={"Host": "example.invalid"}).status_code == 403
    assert client.get("/api/memory/search", params={"workspace_id": workspace.id, "q": "written"}).json() == {
        "records": [], "retrieval": {"vector": {"status": "not_configured"}}}
