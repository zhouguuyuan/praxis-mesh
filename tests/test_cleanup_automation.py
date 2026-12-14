"""Safe reclamation consumes persistent automation without deleting user source, drafts, memories or run history."""
import json

import pytest

from praxismesh.cli import main
from praxismesh.context import ContextEngine
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "main.py").write_text("def initial():\n    return 1\n")
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(source)
        api.scan(workspace.id)
        yield api, workspace, source


def test_default_disabled_preview_is_persistent_and_does_not_mutate(scope):
    api, workspace, source = scope
    job = api.schedule_cleanup(workspace.id, interval_seconds=1)
    assert not job["enabled"] and job["config"]["dry_run"] is True
    now = workspace.touched_at + 3e6
    assert api.automation(clock=lambda: now).tick() == []
    assert api.tasks.list(workspace.id) == []
    with Platform(api.store.home) as restarted:
        scheduler = restarted.automation(clock=lambda: now)
        scheduler.set_enabled(job["id"], True)
        assert len(scheduler.tick()) == 1 and scheduler.tick() == []
        assert restarted.workspaces.get(workspace.id).status == "active"
        assert restarted.project_map(workspace.id) is not None
        task = restarted.tasks.list(workspace.id)[0]
        run = restarted.tasks.runs(task.id)[0]
        assert task.status == "succeeded" and run.status == "succeeded"
        assert run.result["output"]["dry_run"] is True
        assert run.result["output"]["actions"][-1]["dry_run"] is True
        assert run.process_exit_code is None
        assert (source / "main.py").exists()


def test_applied_cleanup_preserves_source_artifacts_memory_and_other_workspace(scope, tmp_path):
    api, workspace, source = scope
    (source / "main.py").write_text("def modified_after_scan():\n    return 2\n")
    artifact = source / "undelivered-draft.txt"
    artifact.write_text("user draft must survive")
    log = api.store.home / "retained-run.log"
    log.write_text("actual retained evidence")
    memory = ContextEngine(api.store)
    mem_scope = memory.workspace_scope(workspace.id)
    record = memory.write(mem_scope, "retained knowledge", source="fixture")
    other = tmp_path / "other"
    other.mkdir()
    (other / "main.py").write_text("x = 1\n")
    protected = api.workspaces.attach(other)
    api.scan(protected.id)
    map_job = api.schedule_map(workspace.id, interval_seconds=4e6, enabled=True)
    job = api.schedule_cleanup(workspace.id, interval_seconds=1, enabled=True, dry_run=False)
    scheduler = api.automation(clock=lambda: workspace.touched_at + 3e6)
    assert len(scheduler.tick()) == 1
    assert api.workspaces.get(workspace.id).status == "recycled"
    assert api.project_map(workspace.id) is None
    assert api.store.connection.execute("SELECT 1 FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone() is None
    assert api.project_map(protected.id) is not None
    assert api.workspaces.get(protected.id).status == "active"
    assert "modified_after_scan" in (source / "main.py").read_text()
    assert artifact.read_text() == "user draft must survive"
    assert log.read_text() == "actual retained evidence"
    assert memory.get(mem_scope, record["id"])["content"] == "retained knowledge"
    task = api.tasks.list(workspace.id)[0]
    run = api.tasks.runs(task.id)[0]
    assert task.status == "succeeded" and run.result["output"]["model_calls"] == 0
    assert run.result["output"]["source_deleted"] is False
    assert set(run.result["output"]["disabled_jobs"]) == {job["id"], map_job["id"]}
    assert not scheduler.job(job["id"])["enabled"]
    assert scheduler.tick() == []
    assert len(api.tasks.runs(task.id)) == 1


def test_real_undelivered_task_cannot_be_exempted_by_maintenance(scope):
    api, workspace, _ = scope
    pending = api.tasks.create(workspace.id, "user unfinished work", acceptance=["actual delivery"])
    job = api.schedule_cleanup(workspace.id, interval_seconds=1, enabled=True, dry_run=False)
    assert api.automation(clock=lambda: workspace.touched_at + 3e6).tick()
    assert api.workspaces.get(workspace.id).status == "active"
    assert api.project_map(workspace.id) is not None
    assert api.tasks.get(pending.id).status == "pending"
    assert api.automation().job(job["id"])["enabled"]


@pytest.mark.parametrize("kind", ["persistent", "external"])
def test_persistent_and_external_never_auto_recycle(scope, kind):
    api, workspace, source = scope
    api.workspaces.configure(workspace.id, kind=kind)
    api.schedule_cleanup(workspace.id, interval_seconds=1, enabled=True, dry_run=False)
    api.automation(clock=lambda: workspace.touched_at + 3e6).tick()
    assert api.workspaces.get(workspace.id).status != "recycled"
    assert api.project_map(workspace.id) is not None
    assert (source / "main.py").exists()


def test_only_current_exact_maintenance_run_is_exempted(scope):
    api, workspace, _ = scope
    task = api.tasks.create(workspace.id, "real user work", acceptance=["pass"])
    run = api.tasks.create_run(task.id, "deterministic:other_operation")
    api.tasks.start_run(run.id)
    with pytest.raises(ValueError, match="deterministic maintenance"):
        api.workspaces.maintain(workspace_id=workspace.id, maintenance_run_id=run.id)
    with pytest.raises(ValueError, match="cross-workspace"):
        api.workspaces.maintain(maintenance_run_id=run.id)
    assert api.workspaces.maintain(now=workspace.touched_at + 3e6) == []


def test_manual_recycle_pauses_jobs_in_same_transaction_and_preview_does_not(scope):
    api, workspace, _ = scope
    map_job = api.schedule_map(workspace.id, enabled=True)
    cleanup_job = api.schedule_cleanup(workspace.id, enabled=True)
    api.workspaces.set_status(workspace.id, "idle")
    scheduler = api.automation()
    assert api.workspaces.recycle(workspace.id)["dry_run"]
    assert scheduler.job(map_job["id"])["enabled"] and scheduler.job(cleanup_job["id"])["enabled"]
    result = api.workspaces.recycle(workspace.id, dry_run=False)
    assert set(result["disabled_jobs"]) == {map_job["id"], cleanup_job["id"]}
    assert all(not job["enabled"] for job in scheduler.jobs(workspace.id))
    assert scheduler.tick() == []


def test_recycle_without_automation_does_not_create_extension_tables(scope):
    api, workspace, _ = scope
    assert api.store.connection.execute("SELECT 1 FROM sqlite_master WHERE name='automation_jobs'").fetchone() is None
    api.workspaces.set_status(workspace.id, "idle")
    assert api.workspaces.recycle(workspace.id, dry_run=False)["disabled_jobs"] == []
    assert api.store.connection.execute("SELECT 1 FROM sqlite_master WHERE name='automation_jobs'").fetchone() is None


def test_recycle_hook_failure_rolls_back_cache_state_and_jobs(scope):
    from praxismesh.workspaces import WorkspaceManager
    api, workspace, _ = scope
    job = api.schedule_map(workspace.id, enabled=True)
    api.workspaces.set_status(workspace.id, "idle")

    def interrupted(db, workspace_id):
        api._workspace_recycled(db, workspace_id)
        raise RuntimeError("synthetic transaction interruption")

    manager = WorkspaceManager(api.store, on_recycled=interrupted)
    with pytest.raises(RuntimeError):
        manager.recycle(workspace.id, dry_run=False)
    assert api.workspaces.get(workspace.id).status == "idle"
    assert api.project_map(workspace.id) is not None
    assert api.automation().job(job["id"])["enabled"] is True


def test_real_clock_cleanup_does_not_refresh_its_own_last_used(scope):
    import time
    api, workspace, _ = scope
    job = api.schedule_cleanup(workspace.id, interval_seconds=60, enabled=True, dry_run=False,
                               idle_after=10, archive_after=20, recycle_after=30)
    now = time.time()
    old = now - 1000
    with api.store.transaction() as db:
        db.execute("UPDATE workspaces SET touched_at=? WHERE id=?", (old, workspace.id))
        db.execute("UPDATE automation_jobs SET next_due_at=? WHERE id=?", (now - 1, job["id"]))
    # Do not advance execution clocks into the future; maintenance Task/Run creation must not count as user activity.
    assert api.automation().tick()
    current = api.workspaces.get(workspace.id)
    assert current.status == "recycled" and current.touched_at == old
    assert api.project_map(workspace.id) is None


def test_scheduled_scan_is_not_user_activity_or_implicit_reactivation(scope):
    import time
    api, workspace, _ = scope
    job = api.schedule_map(workspace.id, interval_seconds=60, enabled=True)
    now, old = time.time(), time.time() - 1000
    with api.store.transaction() as db:
        db.execute("UPDATE workspaces SET touched_at=?,status='idle' WHERE id=?", (old, workspace.id))
        db.execute("UPDATE automation_jobs SET next_due_at=? WHERE id=?", (now - 1, job["id"]))
    assert api.automation().tick()
    current = api.workspaces.get(workspace.id)
    assert current.status == "idle" and current.touched_at == old
    assert api.project_map(workspace.id) is not None


def test_recent_user_activity_is_not_overwritten_by_maintenance(scope, monkeypatch):
    import time
    api, workspace, _ = scope
    job = api.schedule_cleanup(workspace.id, interval_seconds=60, enabled=True, dry_run=False,
                               idle_after=10, archive_after=20, recycle_after=30)
    now = time.time()
    with api.store.transaction() as db:
        db.execute("UPDATE workspaces SET touched_at=? WHERE id=?", (now - 1000, workspace.id))
        db.execute("UPDATE automation_jobs SET next_due_at=? WHERE id=?", (now - 1, job["id"]))
    original = api.workspaces.maintain

    def user_work_arrives(**options):
        task = api.tasks.create(workspace.id, "new real user work", acceptance=["observed"])
        api.program(task.id, "user_operation", lambda: {"fact": 1})
        api.tasks.complete(task.id, {"observed": "actual deterministic result inspected"})
        return original(**options)

    monkeypatch.setattr(api.workspaces, "maintain", user_work_arrives)
    assert api.automation().tick()
    assert api.workspaces.get(workspace.id).status == "active"
    assert api.workspaces.get(workspace.id).touched_at >= now
    assert api.project_map(workspace.id) is not None


def test_cli_schedule_status_and_preview(scope, capsys):
    api, workspace, _ = scope
    base = ["--data-home", str(api.store.home), "workspace"]
    assert main(base + ["cleanup-schedule", workspace.id]) == 0
    job = json.loads(capsys.readouterr().out)
    assert not job["enabled"] and job["config"]["dry_run"]
    assert main(base + ["cleanup-status", workspace.id]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["source_deletion_supported"] is False and len(status["jobs"]) == 1
    assert main(base + ["maintain", "--workspace-id", workspace.id, "--dry-run"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    assert main(base + ["cleanup-schedule", workspace.id, "--idle-after", "nan"]) == 2
    assert "cleanup thresholds" in capsys.readouterr().err
