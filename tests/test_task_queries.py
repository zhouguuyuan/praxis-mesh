"""Shared Task reads retain domain views without per-item database round trips."""
from dataclasses import asdict

import pytest

from praxismesh.core.store import Store, encode
from praxismesh.organization import OrganizationService
from praxismesh.tasks import TaskManager
from praxismesh.workspaces import WorkspaceManager


@pytest.fixture
def tasks(tmp_path):
    with Store(tmp_path / "data") as store:
        first = tmp_path / "first"
        second = tmp_path / "second"
        first.mkdir()
        second.mkdir()
        workspaces = WorkspaceManager(store)
        yield TaskManager(store), workspaces.attach(first), workspaces.attach(second)


@pytest.mark.parametrize("count", [0, 1, 25])
def test_list_uses_one_query_independent_of_task_count(tasks, count):
    manager, workspace, other = tasks
    expected = [manager.create(workspace.id, f"Target {index}", acceptance=["acceptance"]) for index in range(count)]
    manager.create(other.id, "Other Workspace", acceptance=["acceptance"])
    statements = []
    manager.store.connection.set_trace_callback(statements.append)
    try:
        result = manager.list(workspace.id)
    finally:
        manager.store.connection.set_trace_callback(None)
    assert result == expected
    assert len(statements) == 1
    assert statements[0].lstrip().upper().startswith("SELECT")


def test_list_preserves_order_and_task_data(tasks):
    manager, workspace, _ = tasks
    for index in range(4):
        manager.create(workspace.id, f"Target {index}", context="Private context",
                       constraints=["Constraint one", "Constraint two"], acceptance=["Acceptance one", "Acceptance two"], slice_id="shared")
    # Equal creation times still sort stably by ID, not insertion order.
    manager.store.connection.execute("UPDATE tasks SET created_at=1")
    result = manager.list(workspace.id)
    assert [item.id for item in result] == sorted(item.id for item in result)
    for item in result:
        assert asdict(item) == asdict(manager.get(item.id))
        assert item.constraints == ("Constraint one", "Constraint two")
        assert item.acceptance == ("Acceptance one", "Acceptance two")
        assert item.context == "Private context"
        assert item.slice_id == "shared"
        assert item.owner_role_id is None
        assert item.progress == {}


@pytest.mark.parametrize("checkpoint", [{"stage": "tie winner"}, {}, None])
def test_owned_tasks_keep_latest_checkpoint_and_single_query(tasks, checkpoint):
    manager, workspace, _ = tasks
    service = OrganizationService(manager.store)
    organization = service.create("Query test", workspace_id=workspace.id)
    role = service.create_role(organization.id, "Project")
    agent = service.register(organization.id, workspace.id, "codex")
    lease = service.acquire(agent.id, role.id)
    plain = manager.create(workspace.id, "Unassigned", acceptance=["acceptance"])
    idle = service.create_task(role.id, workspace.id, "No execution record", ["acceptance"], priority=-3)
    active = service.create_task(role.id, workspace.id, "Execution history exists", ["acceptance"], priority=7)

    def execution(identifier, task_id, created_at, progress):
        with manager.store.transaction() as db:
            # Synthetic historical receipts without Runtime; larger rowid need not mean later created_at.
            db.execute(
                "INSERT INTO executions(id,task_id,agent_id,appointment_id,token,status,checkpoint_json,created_at,updated_at) "
                "VALUES(?,?,?,?,?,'yielded',?,?,?)",
                (identifier, task_id, agent.id, lease.id, lease.token, encode(progress), created_at, created_at),
            )

    execution("newest-time", active.id, 200, {"stage": "newest time"})
    execution("older-time-larger-rowid", active.id, 100, {"stage": "old"})
    assert manager.get(active.id).progress == {"stage": "newest time"}
    execution("tie-larger-rowid", active.id, 200, checkpoint)
    # Historical Runs cannot imply Role ownership or leak unassigned-task progress.
    execution("unowned-history", plain.id, 300, {"must": "not surface"})

    expected = [manager.get(item.id) for item in (plain, idle, active)]
    assert expected[0].owner_role_id is None
    assert expected[0].priority == 0
    assert expected[0].progress == {}
    assert expected[1].owner_role_id == role.id
    assert expected[1].priority == -3
    assert expected[1].progress == {}
    assert expected[2].owner_role_id == role.id
    assert expected[2].priority == 7
    assert expected[2].progress == checkpoint

    for item in expected:
        statements = []
        manager.store.connection.set_trace_callback(statements.append)
        try:
            result = manager.get(item.id)
        finally:
            manager.store.connection.set_trace_callback(None)
        assert result == item
        assert len(statements) == 1
    statements = []
    manager.store.connection.set_trace_callback(statements.append)
    try:
        result = manager.list(workspace.id)
    finally:
        manager.store.connection.set_trace_callback(None)
    assert result == expected
    assert len(statements) == 1


def test_unknown_workspace_list_and_missing_task_keep_existing_contract(tasks):
    manager, _, _ = tasks
    assert manager.list("missing-workspace") == []
    with pytest.raises(ValueError, match="Task does not exist"):
        manager.get("missing-task")
