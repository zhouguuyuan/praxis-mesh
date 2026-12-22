"""真实 SQLite/文件地图的确定性维护；不调用模型或安装服务。"""
import json

import pytest

from praxismesh.cli import main
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text("def alpha():\n    return 1\n")
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(source)
        yield api, workspace, source


def test_program_uses_task_run_events_without_fake_process_exit(scope):
    api, workspace, _ = scope
    task = api.tasks.create(workspace.id, "deterministic", acceptance=["output verified"])
    run = api.program(task.id, "extract", lambda: {"fact": 3})
    assert run.status == "succeeded" and run.process_exit_code is None
    assert run.result["execution_kind"] == "in_process"
    assert run.result["output"] == {"fact": 3}
    assert run.result["process_exit_code"] is None
    assert api.tasks.get(task.id).status == "awaiting_acceptance"
    assert "program.completed" in {e["kind"] for e in api.events(workspace.id, task_id=task.id)}
    assert not api.project_map(workspace.id)  # 缺地图不阻断普通确定性任务。


@pytest.mark.parametrize("kind", ["exception", "invalid_output"])
def test_failed_program_retains_error_and_never_replays(scope, kind):
    api, workspace, _ = scope
    task = api.tasks.create(workspace.id, "failure", acceptance=["verified"])
    calls = []

    def callback():
        calls.append(1)
        if kind == "exception":
            raise RuntimeError("actual synthetic failure")
        return "not structured facts"

    with pytest.raises((RuntimeError, ValueError)):
        api.program(task.id, "failure", callback)
    run = api.tasks.runs(task.id)[0]
    assert calls == [1] and run.status == "failed"
    assert run.result["partial_effects"] == "unknown"
    assert run.result["error"]["type"] in {"RuntimeError", "ValueError"}
    assert run.process_exit_code is None


def test_scan_without_changes_does_not_rewrite_map_or_emit(scope):
    api, workspace, _ = scope
    first = api.scan(workspace.id)
    first_row = api.store.connection.execute(
        "SELECT payload_json,updated_at FROM project_maps WHERE workspace_id=?", (workspace.id,)
    ).fetchone()
    first_event_count = len(api.events(workspace.id, limit=1000))

    second = api.scan(workspace.id)

    second_row = api.store.connection.execute(
        "SELECT payload_json,updated_at FROM project_maps WHERE workspace_id=?", (workspace.id,)
    ).fetchone()
    assert second["physical"] == first["physical"]
    assert second_row == first_row
    assert len(api.events(workspace.id, limit=1000)) == first_event_count


def test_interval_disabled_default_and_restart_consumes_same_queue(scope):
    api, workspace, source = scope
    job = api.schedule_map(workspace.id, interval_seconds=60)
    assert job["enabled"] is False
    scheduler = api.automation(clock=lambda: job["next_due_at"] + 1)
    assert scheduler.tick() == [] and api.project_map(workspace.id) is None
    scheduler.set_enabled(job["id"], True)
    # 新宿主消费同一持久队列，不为每次重启重复登记维护 job。
    with Platform(api.store.home) as restarted:
        scheduler = restarted.automation(clock=lambda: job["next_due_at"] + 1)
        result = scheduler.tick()
        assert len(result) == 1 and scheduler.tick() == []
        task = restarted.tasks.list(workspace.id)[0]
        run = restarted.tasks.runs(task.id)[0]
        assert task.status == "succeeded" and run.status == "succeeded"
        assert run.result["output"]["model_calls"] == 0
        assert run.result["output"]["scan_status"] == "complete"
        assert run.result["output"]["runtime_verified"] is False
        assert restarted.project_map(workspace.id)["physical"]["files"][0]["path"] == "main.py"
        assert [p.name for p in source.iterdir()] == ["main.py"]
        status = restarted.map_maintenance_status(workspace.id)
        assert status["map_present"] and status["freshness"] == "unknown"
        assert status["execution_gate"] is False and len(status["jobs"]) == 1
        (source / "main.py").write_text("def beta():\n    return 2\n")
        later = restarted.automation(clock=lambda: job["next_due_at"] + 61)
        assert len(later.tick()) == 1
        assert restarted.project_map(workspace.id)["incremental"]["changed"] == ["main.py"]


def test_partial_scan_is_not_relabelled_complete(scope, monkeypatch):
    api, workspace, source = scope
    from praxismesh import intelligence
    original = intelligence.analyze
    (source / "other.py").write_text("value = 2\n")
    monkeypatch.setattr(intelligence, "analyze", lambda root, previous=None: original(root, previous, limits=intelligence.Limits(max_files=1)))
    job = api.schedule_map(workspace.id, interval_seconds=1, enabled=True)
    assert api.automation(clock=lambda: job["next_due_at"] + 1).tick()
    assert api.project_map(workspace.id)["status"] == "partial"
    task = api.tasks.list(workspace.id)[0]
    assert api.tasks.runs(task.id)[0].result["output"]["scan_status"] == "partial"
    assert "完整或部分" in task.acceptance[0]
    assert api.map_maintenance_status(workspace.id)["freshness"] == "unknown"
    assert api.store.connection.execute("SELECT 1 FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone() is None


def test_cli_schedule_status_and_bounded_worker(scope, capsys):
    api, workspace, _ = scope
    base = ["--data-home", str(api.store.home)]
    assert main(base + ["map", "schedule", workspace.id, "--interval", "60"]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert main(base + ["map", "maintenance-status", workspace.id]) == 0
    assert json.loads(capsys.readouterr().out)["execution_gate"] is False
    assert main(base + ["automation", "worker", "--max-ticks", "1"]) == 0
    assert json.loads(capsys.readouterr().out) == {"tick": 1, "dispatched": []}
    assert main(base + ["automation", "worker", "--max-ticks", "0"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["type"] == "ValueError"
    assert main(base + ["map", "schedule", workspace.id]) == 2
    assert "已存在" in capsys.readouterr().err
