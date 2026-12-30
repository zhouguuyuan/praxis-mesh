"""真实 HTTP → 既有 Workspace/Automation 服务；不调用模型。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def scope(tmp_path):
    home = tmp_path / "state"
    root = tmp_path / "source"
    root.mkdir()
    (root / "main.py").write_text("value = 1\n")
    with TestClient(create_app(home, token="workspace-test-only"), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer workspace-test-only"}) as client:
        response = client.post("/api/workspaces", json={"path": str(root), "kind": "temporary"})
        assert response.status_code == 201
        yield client, home, root, response.json()["id"]


def test_coordination_sync_uses_registered_workspace_and_same_sdk_inbox(scope):
    client, home, root, workspace = scope
    url = f'/api/workspaces/{workspace}/coordination/sync'
    person = dict(session='a' * 32, owner='b' * 32, busy=False)
    assert client.post(url, headers={'Authorization': ''}, json=person).status_code == 401
    for invalid in ([person], {**person, 'cwd': str(root)}, {**person, 'operation': {'action': 'leave'}}):
        rejected = client.post(url, json=invalid)
        assert rejected.status_code == 400 and person['owner'] not in rejected.text
    response = client.post(url, json={**person, 'operation': {'action': 'claim', 'paths': ['main.py']}})
    assert response.status_code == 200 and response.headers['cache-control'] == 'no-store'
    current = response.json()
    assert current['status'] == 'claimed' and current['workspace_id'] == workspace
    assert 'observation' not in current and person['session'] not in response.text
    assert client.post(url, json={**person, 'session': 'f' * 32}).status_code == 400
    with Platform(home) as api:
        other = dict(session='c' * 32, owner='d' * 32, busy=False)
        sent = api.coordination.exchange(root, 'sync', {**other, 'operation': {
            'action': 'tell', 'to': current['id'], 'text': 'from-sdk'}})
    result = client.post(url, json={**person, 'operation': {'action': 'renew', 'note': 'working'}}).json()
    assert result['inbox'][0]['id'] == sent['operation']['id'] and result['active'][0]['note'] == 'working'
    assert not client.post(url, json={**person, 'ack': [sent['operation']['id']]}).json()['inbox']


def test_recycle_requires_explicit_apply_and_never_deletes_user_files(scope):
    client, home, root, workspace = scope
    (root / "uncommitted.txt").write_text("user work")
    scan = client.post(f"/api/workspaces/{workspace}/scan")
    assert scan.status_code == 200
    job = client.post(f"/api/workspaces/{workspace}/map/schedule", json={"enabled": True}).json()
    assert job["enabled"] is True
    assert client.post(f"/api/workspaces/{workspace}/recycle", json={}).status_code == 400
    assert client.post(f"/api/workspaces/{workspace}/status", json={"status": "idle"}).status_code == 200
    preview = client.post(f"/api/workspaces/{workspace}/recycle", json={}).json()
    assert preview["dry_run"] is True and not preview["source_deleted"] and not preview["artifacts_deleted"]
    assert client.get(f"/api/workspaces/{workspace}/map").status_code == 200
    with Platform(home) as api:
        assert api.automation().job(job["id"])["enabled"] is True
    applied = client.post(f"/api/workspaces/{workspace}/recycle", json={"dry_run": False}).json()
    assert applied["dry_run"] is False
    assert client.get(f"/api/workspaces/{workspace}/map").status_code == 404
    assert (root / "main.py").read_text() == "value = 1\n"
    assert (root / "uncommitted.txt").read_text() == "user work"
    with Platform(home) as api:
        assert api.workspaces.get(workspace).status == "recycled"
        assert api.automation().job(job["id"])["enabled"] is False


def test_undelivered_task_blocks_lifecycle_and_recycle(scope):
    client, _, root, workspace = scope
    assert client.post("/api/tasks", json={"workspace_id": workspace, "goal": "保留未交付工作", "acceptance": ["真实证据"]}).status_code == 201
    assert client.post(f"/api/workspaces/{workspace}/status", json={"status": "archived"}).status_code == 400
    assert client.post(f"/api/workspaces/{workspace}/recycle", json={"dry_run": False}).status_code == 400
    assert (root / "main.py").is_file()


def test_schedule_consumes_existing_queue_and_keeps_unknown_freshness(scope):
    client, home, root, workspace = scope
    status = client.get(f"/api/workspaces/{workspace}/map/maintenance").json()
    assert status["map_present"] is False and status["freshness"] == "unknown" and status["execution_gate"] is False
    job_response = client.post(f"/api/workspaces/{workspace}/map/schedule", json={"interval_seconds": 60})
    assert job_response.status_code == 201
    job = job_response.json()
    assert job["enabled"] is False and job["callback"] == "project_scan"
    assert client.post(f"/api/workspaces/{workspace}/map/schedule", json={}).status_code == 400
    assert client.post(f"/api/automation/jobs/{job['id']}/state", json={"enabled": True}).status_code == 200
    with Platform(home) as api:
        triggers = api.automation(clock=lambda: job["next_due_at"] + 1).tick()
        assert len(triggers) == 1
        assert api.tasks.runs(api.tasks.list(workspace)[0].id)[0].result["output"]["model_calls"] == 0
    status = client.get(f"/api/workspaces/{workspace}/map/maintenance").json()
    assert status["map_present"] and status["freshness"] == "unknown" and not status["execution_gate"]
    assert len(list(root.iterdir())) == 1


def test_cleanup_plan_is_disabled_preview_and_does_not_accept_execution_identity(scope):
    client, _, root, workspace = scope
    response = client.post(f"/api/workspaces/{workspace}/cleanup/schedule", json={})
    assert response.status_code == 201
    job = response.json()
    assert job["enabled"] is False and job["config"]["dry_run"] is True
    assert job["callback"] == "workspace_maintenance"
    status = client.get(f"/api/workspaces/{workspace}/cleanup").json()
    assert status["source_deletion_supported"] is False and status["artifact_deletion_supported"] is False
    assert len(status["jobs"]) == 1 and list(root.iterdir())[0].name == "main.py"
    assert client.post(f"/api/workspaces/{workspace}/cleanup/schedule", json={"maintenance_run_id": "forged"}).status_code == 422


@pytest.mark.parametrize("path,payload", [
    ("status", {"status": "deleted"}), ("recycle", {"dry_run": "false"}),
    ("map/schedule", {"interval_seconds": 0}), ("map/schedule", {"enabled": "yes"}),
])
def test_lifecycle_rejects_ambiguous_or_unsafe_inputs(scope, path, payload):
    client, _, _, workspace = scope
    assert client.post(f"/api/workspaces/{workspace}/{path}", json=payload).status_code == 422
