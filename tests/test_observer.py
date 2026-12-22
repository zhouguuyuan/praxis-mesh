"""减量观察者的可核验边界：只读提案、有界输出、同结论幂等且不调用模型。"""
import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


def _scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text("def main():\n    return 1\n", encoding="utf-8")
    (source / "unused.py").write_text("def unused():\n    return 2\n", encoding="utf-8")
    (source / "copy.py").write_text((source / "unused.py").read_text(), encoding="utf-8")
    api = Platform(tmp_path / "state")
    return api, api.workspaces.attach(source), source


def test_observer_is_disabled_bounded_and_propose_only(tmp_path):
    api, workspace, source = _scope(tmp_path)
    try:
        job = api.schedule_observer(workspace.id, interval_seconds=60, max_proposals=1)
        assert job["enabled"] is False
        assert job["config"]["max_proposals"] == 1
        api.automation().set_enabled(job["id"], True)
        api.automation(clock=lambda: job["next_due_at"]).tick()
        report = api.observer_status(workspace.id)["report"]
        assert report["schema"] == "praxismesh.observer/1"
        assert len(report["proposals"]) == 1
        assert report["proposals"][0]["confidence"] == "static_candidate"
        assert "观察者不删除" in report["proposals"][0]["action"]
        assert report["model_calls"] == 0 and report["source_deleted"] is False
        assert (source / "unused.py").exists() and (source / "copy.py").exists()
    finally:
        api.close()


def test_observer_same_report_does_not_create_another_task_or_run(tmp_path):
    api, workspace, _ = _scope(tmp_path)
    try:
        job = api.schedule_observer(workspace.id, interval_seconds=60, enabled=True)
        api.automation(clock=lambda: job["next_due_at"]).tick()
        first_tasks = api.tasks.list(workspace.id)
        first_runs = api.tasks.runs(first_tasks[-1].id)
        api.automation(clock=lambda: job["next_due_at"] + 1).tick()
        assert len(api.tasks.list(workspace.id)) == len(first_tasks)
        assert api.tasks.runs(first_tasks[-1].id)[0].id == first_runs[0].id
        (tmp_path / "source" / "new.py").write_text("def new():\n    return 3\n", encoding="utf-8")
        api.automation(clock=lambda: job["next_due_at"] + 61).tick()
        assert len(api.tasks.list(workspace.id)) == len(first_tasks)
        assert api.tasks.runs(first_tasks[-1].id)[0].id == first_runs[0].id
        assert api.observer_status(workspace.id)["report"]["counts"]["files"] == 4
    finally:
        api.close()


def test_observer_claim_rejects_inflight_replay(tmp_path):
    api, workspace, _ = _scope(tmp_path)
    try:
        from praxismesh.observer import _claim, _finish_claim
        first = _claim(api, workspace.id, 1000)
        with pytest.raises(ValueError, match="不会并发或自动重放"):
            _claim(api, workspace.id, 1001)
        _finish_claim(api, workspace.id, *first, 1002)
        assert _claim(api, workspace.id, 1003) == first
    finally:
        api.close()


def test_observer_does_not_merge_different_task_contracts(tmp_path):
    api, workspace, _ = _scope(tmp_path)
    try:
        api.tasks.create(workspace.id, "same goal", acceptance=["evidence a"])
        api.tasks.create(workspace.id, "same goal", acceptance=["evidence b"])
        from praxismesh.observer import observe
        report, _ = observe(api, workspace.id, {"max_proposals": 10, "stale_after_days": 14, "min_duplicate_bytes": 256}, 1000)
        assert not any(item["kind"] == "duplicate_task" for item in report["proposals"])
    finally:
        api.close()


def test_observer_routes_schedule_a_disabled_plan(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text("print('fixture')\n", encoding="utf-8")
    state = tmp_path / "state"
    with Platform(state) as api:
        workspace = api.workspaces.attach(source)
    headers = {"Authorization": "Bearer observer-api"}
    with TestClient(create_app(state, token="observer-api"), base_url="http://127.0.0.1", headers=headers) as client:
        response = client.post(f"/api/workspaces/{workspace.id}/observer/schedule", json={"max_proposals": 3})
        assert response.status_code == 201
        assert response.json()["enabled"] is False
        assert response.json()["config"]["max_proposals"] == 3
        status = client.get(f"/api/workspaces/{workspace.id}/observer")
        assert status.status_code == 200 and len(status.json()["jobs"]) == 1


def test_observer_partial_map_does_not_offer_orphan_deletion(tmp_path):
    api, workspace, _ = _scope(tmp_path)
    try:
        api.schedule_observer(workspace.id, enabled=True, max_proposals=10)
        # A deliberately tiny scan budget is not exposed by the observer; replacing the map
        # with a partial document proves the conservative branch independently.
        document = api.scan(workspace.id)
        document["status"] = "partial"
        api.scan = lambda workspace_id: document
        report, _ = __import__("praxismesh.observer", fromlist=["observe"]).observe(
            api, workspace.id, {"max_proposals": 10, "stale_after_days": 14, "min_duplicate_bytes": 256}, 1000)
        assert not any(item["kind"] in {"orphan_module", "duplicate_files"} for item in report["proposals"])
        assert any("地图为 partial" in item for item in report["unknown"])
        assert report["delta"] is None
    finally:
        api.close()
