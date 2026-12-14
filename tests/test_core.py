from dataclasses import asdict
from pathlib import Path
import sqlite3

import pytest

from praxismesh.core.store import Store
from praxismesh.workspaces import WorkspaceManager, discover_root
from praxismesh.tasks import TaskManager


@pytest.fixture
def platform(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname='sample'\n")
    with Store(tmp_path / "data") as store:
        workspaces = WorkspaceManager(store)
        workspace = workspaces.attach(project)
        yield store, workspaces, workspace, TaskManager(store)


def task(manager, workspace, **kwargs):
    return manager.create(workspace.id, "Implement functionality", acceptance=["Regression passes"], **kwargs)


def test_attach_no_project_state_and_persist(platform):
    store, workspaces, workspace, _ = platform
    root = Path(workspace.root)
    (root / "src").mkdir()
    same = workspaces.attach(root / "src", "persistent")
    assert same.id == workspace.id
    assert same.kind == "persistent"
    assert sorted(p.name for p in root.iterdir()) == ["pyproject.toml", "src"]
    with Store(store.home) as second:
        assert WorkspaceManager(second).get(same.id).kind == "persistent"


def test_unmarked_subdirectory_matches_registered_workspace(tmp_path):
    project = tmp_path / "plain-project"
    child = project / "src/deep"
    child.mkdir(parents=True)
    with Store(tmp_path / "data") as store:
        workspaces = WorkspaceManager(store)
        parent = workspaces.attach(project)
        assert workspaces.attach(child).id == parent.id
        # A later independent Git child project must not inherit parent identity.
        (child / ".git").mkdir()
        assert workspaces.attach(child).id != parent.id


def test_nested_git_identity(platform):
    _, workspaces, workspace, _ = platform
    root = Path(workspace.root)
    (root / ".git").mkdir()
    nested = root / "nested"
    nested.mkdir()
    (nested / ".git").write_text("gitdir: ../other\n")
    assert workspaces.attach(nested).id != workspace.id


def test_root_discovery_file(platform):
    _, _, workspace, _ = platform
    assert discover_root(Path(workspace.root) / "pyproject.toml") == Path(workspace.root)


def test_recycle_never_deletes_source_or_artifact(platform):
    store, workspaces, workspace, _ = platform
    root = Path(workspace.root)
    (root / "uncommitted.txt").write_text("user source")
    artifact = store.home / "runs/retained/result.txt"
    artifact.parent.mkdir(parents=True)
    artifact.write_text("undelivered")
    workspaces.set_status(workspace.id, "idle")
    assert workspaces.recycle(workspace.id)["dry_run"]
    assert workspaces.get(workspace.id).status == "idle"
    assert workspaces.recycle(workspace.id, dry_run=False)["source_deleted"] is False
    assert (root / "uncommitted.txt").read_text() == "user source"
    assert artifact.read_text() == "undelivered"
    assert workspaces.attach(root).id == workspace.id


def test_maintenance_preserves_persistent(platform):
    _, workspaces, workspace, _ = platform
    workspaces.configure(workspace.id, kind="persistent")
    workspaces.maintain(now=workspace.touched_at + 3e6)
    assert workspaces.get(workspace.id).status == "archived"
    with pytest.raises(ValueError):
        workspaces.recycle(workspace.id, dry_run=False)


def test_busy_workspace_cannot_recycle(platform):
    _, workspaces, workspace, tasks = platform
    task(tasks, workspace)
    with pytest.raises(ValueError, match="undelivered"):
        workspaces.set_status(workspace.id, "idle")
    assert workspaces.maintain(now=workspace.touched_at + 3e6) == []


def test_external_access(platform, tmp_path):
    store, workspaces, workspace, _ = platform
    outside = tmp_path / "external.txt"
    outside.write_text("other")
    with pytest.raises(PermissionError):
        workspaces.access(workspace.id, outside)
    workspaces.configure(workspace.id, external_policy="read-only")
    assert workspaces.access(workspace.id, outside) == outside
    with pytest.raises(PermissionError):
        workspaces.access(workspace.id, outside, write=True)
    workspaces.configure(workspace.id, external_policy="allow")
    with pytest.raises(PermissionError):
        workspaces.access(workspace.id, store.path)


def test_tasks_acceptance_not_native_exit(platform):
    store, _, workspace, tasks = platform
    item = task(tasks, workspace)
    run = tasks.create_run(item.id, "fixture")
    tasks.start_run(run.id)
    tasks.finish_run(run.id, "succeeded", {"native": "success"}, 0)
    assert tasks.get(item.id).status == "awaiting_acceptance"
    with pytest.raises(ValueError):
        tasks.complete(item.id, {})
    complete = tasks.complete(item.id, {"Regression passes": "pytest scoped: exit 0"})
    assert complete.status == "succeeded"
    assert store.events(workspace.id) == [] or all(e["task_id"] is None for e in store.events(workspace.id))
    assert store.events(workspace.id, task_id=item.id)[-1]["kind"] == "task.completed"
    with pytest.raises(ValueError):
        tasks.create_run(item.id, "fixture")


def test_run_duplicate_and_terminal_immutable(platform):
    _, _, workspace, tasks = platform
    item = task(tasks, workspace)
    run = tasks.create_run(item.id, "fixture")
    with pytest.raises(ValueError):
        tasks.create_run(item.id, "fixture")
    with pytest.raises(ValueError):
        tasks.cancel(item.id)
    tasks.finish_run(run.id, "unknown", {"reason": "missing native receipt"}, 0)
    assert tasks.get(item.id).status == "unknown"
    with pytest.raises(ValueError):
        tasks.finish_run(run.id, "succeeded", {}, 0)
    resumed = tasks.create_run(item.id, "fixture")
    assert resumed.id != run.id


def test_task_slice_messages_and_events(platform):
    store, _, workspace, tasks = platform
    one = task(tasks, workspace, context="private one")
    two = task(tasks, workspace, context="private two")
    with pytest.raises(PermissionError):
        tasks.message(one.id, two.id, "leak")
    shared = task(tasks, workspace, slice_id=one.slice_id)
    tasks.message(one.id, shared.id, "same slice")
    assert not any(e["payload"].get("content") == "same slice" for e in store.events(workspace.id, task_id=two.id))
    assert store.events(workspace.id, task_id=shared.id)[-1]["payload"]["content"] == "same slice"


def test_transaction_rolls_back_event_and_state(platform):
    store, _, workspace, _ = platform
    with pytest.raises(RuntimeError):
        with store.transaction() as db:
            db.execute("UPDATE workspaces SET status='bad'")
            store.emit(db, "bad.event", workspace_id=workspace.id)
            raise RuntimeError("rollback")
    assert WorkspaceManager(store).get(workspace.id).status == "active"
    assert all(event["kind"] != "bad.event" for event in store.events(workspace.id))


def test_require_acceptance(platform):
    _, _, workspace, tasks = platform
    with pytest.raises(ValueError):
        tasks.create(workspace.id, "no acceptance")
    with pytest.raises(ValueError):
        tasks.create(workspace.id, "goal", acceptance=["same", "same"])


def test_concurrent_cold_initialization(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    home = tmp_path / "concurrent"
    def open_and_write(index):
        with Store(home) as store:
            with store.transaction() as db:
                store.emit(db, "concurrent", workspace_id="fixture", payload={"index": index})
            return store.connection.execute("PRAGMA journal_mode").fetchone()[0]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(open_and_write, range(24))) == ["wal"] * 24
    with Store(home) as store:
        assert len(store.events("fixture")) == 24
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 7


def test_version_one_migrates_without_losing_state(platform):
    store, _, workspace, _ = platform
    store.connection.execute("DROP TABLE map_baselines")
    store.connection.execute("PRAGMA user_version=1")
    with Store(store.home) as upgraded:
        assert WorkspaceManager(upgraded).get(workspace.id).id == workspace.id
        assert upgraded.connection.execute("SELECT count(*) FROM map_baselines").fetchone()[0] == 0
        assert upgraded.connection.execute("PRAGMA user_version").fetchone()[0] == 7


def test_future_database_version(tmp_path):
    home = tmp_path / "future"
    home.mkdir()
    with sqlite3.connect(home / "platform.sqlite3") as db:
        db.execute("PRAGMA user_version=99")
    with pytest.raises(ValueError, match="99"):
        Store(home)
