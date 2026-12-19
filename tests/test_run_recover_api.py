"""孤儿 Run 显式恢复 HTTP 入口；只用临时数据库，不启动原生进程或模型。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app

TOKEN = "recover-test-only"
HEADERS = {"Authorization": "Bearer " + TOKEN}


@pytest.fixture
def orphan(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, "孤儿运行", acceptance=("调用方单独核实",))
        other = api.tasks.create(workspace.id, "另一任务", acceptance=("隔离",))
        # 模拟原宿主崩溃：数据库仍为 pending，但本服务未持有该 Run。
        run = api.tasks.create_run(task.id, "fixture")
        yield api.store.home, task, other, run


def client_for(home):
    return TestClient(create_app(home, token=TOKEN), base_url="http://127.0.0.1")


def test_requires_auth_explicit_attestation_and_task_scope(orphan):
    home, task, other, run = orphan
    path = f"/api/tasks/{task.id}/runs/{run.id}/recover"
    with client_for(home) as client:
        assert client.post(path, json={"owner_stopped": True}).status_code == 401
        for body in ({}, {"owner_stopped": False}, {"owner_stopped": "true"}, {"owner_stopped": True, "x": 1}):
            assert client.post(path, json=body, headers=HEADERS).status_code == 422
        response = client.post(f"/api/tasks/{other.id}/runs/{run.id}/recover",
                               json={"owner_stopped": True}, headers=HEADERS)
        assert response.status_code == 403
    with Platform(home) as api:
        assert api.tasks.get_run(run.id).status == "pending"


def test_command_retries_and_conflicts_across_sdk_and_http(orphan):
    home, task, _, run = orphan
    path = f"/api/tasks/{task.id}/runs/{run.id}/recover"
    headers = HEADERS | {"Idempotency-Key": "resolve"}
    body = {"owner_stopped": True}
    with client_for(home) as client, Platform(home) as api:
        def conflict(key, code):
            response = client.post(path, json=body, headers=HEADERS | {"Idempotency-Key": key})
            assert response.status_code == 409
            assert response.json()["code"] == code and response.json()["automatic_retry"] is False

        assert client.post(path, json=body | {"idempotency_key": "other"}, headers=headers).status_code == 400
        api.create_task(task.workspace_id, "不同操作", acceptance=["pass"], idempotency_key="taken")
        conflict("taken", "conflict")
        from praxismesh.commands import request

        cmd = request("execution.recover", "busy", task_id=task.id, run_id=run.id, owner_stopped=True)

        def fail(_):
            conflict("busy", "in_flight")
            raise RuntimeError("interrupted")

        with pytest.raises(RuntimeError, match="interrupted"):
            api.commands.dispatch(cmd, fail)
        conflict("busy", "already_failed")
        response = client.post(path, json=body, headers=headers)
        assert response.status_code == 200
        retry = client.post(path, json=body | {"idempotency_key": "resolve"}, headers=HEADERS)
        assert retry.status_code == 200 and retry.json() == response.json()


def test_marks_unknown_without_replay_and_refuses_second_recover(orphan):
    home, task, _, run = orphan
    path = f"/api/tasks/{task.id}/runs/{run.id}/recover"
    with client_for(home) as client:
        response = client.post(path, json={"owner_stopped": True}, headers=HEADERS)
        assert response.status_code == 200
        body = response.json()
        assert body["status"] == "unknown" and body["process_exit_code"] is None
        assert body["result"]["authority"] == "caller_attestation"
        assert body["result"]["native_cleanup"] == "unknown" and body["result"]["automatic_replay"] is False
        assert client.post(path, json={"owner_stopped": True}, headers=HEADERS).status_code == 400
    with Platform(home) as api:
        assert api.tasks.get(task.id).status == "unknown"
        assert len(api.tasks.runs(task.id)) == 1
