"""Role queues reuse Task views; reads/readiness refresh stay within this operation’s scope."""
import json
import subprocess
import sys
from dataclasses import asdict

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        organization = service.create("Queue query", workspace_id=workspace.id)
        role = service.create_role(organization.id, "Project")
        yield platform, service, workspace, organization, role


@pytest.mark.parametrize("count", [0, 1, 25])
@pytest.mark.parametrize("refresh", [False, True])
def test_queue_query_count_does_not_grow_with_tasks(setup, count, refresh):
    platform, service, workspace, _, role = setup
    expected = [service.create_task(role.id, workspace.id, f"Target {index}", ["acceptance"])
                for index in range(count)]
    statements = []
    platform.store.connection.set_trace_callback(statements.append)
    try:
        result = service.queue(role.id, refresh=refresh)
    finally:
        platform.store.connection.set_trace_callback(None)
    assert [item["id"] for item in result] == [item.id for item in expected]
    selects = [statement for statement in statements if statement.lstrip().upper().startswith("SELECT")]
    # Two Role-validation queries plus one complete queue read, independent of task count.
    assert len(selects) == 3
    if not refresh:
        assert len(statements) == 3


def test_queue_keeps_sort_metadata_checkpoint_and_task_fields(setup):
    platform, service, workspace, organization, role = setup
    definitions = [(False, 100), (True, -10), (True, 5), (False, 100)]
    items = [service.create_task(role.id, workspace.id, f"Target {index}", ["acceptance"],
                                 constraints=["Constraints"], context="Private context", human=human, priority=priority)
             for index, (human, priority) in enumerate(definitions)]
    other_role = service.create_role(organization.id, "Other responsibility")
    service.create_task(other_role.id, workspace.id, "Other Role’s task", ["acceptance"])
    platform.tasks.create(workspace.id, "Unassigned task", acceptance=["acceptance"])
    agent = service.register(organization.id, workspace.id, "manual")
    lease = service.acquire(agent.id, role.id)
    execution = service.claim(lease.id, lease.token, items[2].id)
    service.checkpoint(execution.id, lease.token, {"artifact": "retained.txt"})
    service.finish(execution.id, lease.token, "done", {"acceptance": "Caller evidence in local tests"})
    platform.store.connection.execute("UPDATE tasks SET created_at=1")

    expected = [dict(asdict(platform.tasks.get(task.id)), role_id=role.id, human=human)
                for task, (human, _) in zip(items, definitions, strict=True)]
    expected.sort(key=lambda item: (-int(item["human"]), -item["priority"], item["created_at"], item["id"]))
    assert service.queue(role.id, refresh=False) == expected
    assert next(item for item in expected if item["id"] == items[2].id)["progress"] == {"artifact": "retained.txt"}
    assert all(type(item["human"]) is bool for item in expected)
    assert next(item for item in expected if item["id"] == items[2].id)["status"] == "done"


@pytest.fixture
def pending_scopes(setup, tmp_path):
    platform, service, workspace, organization, role = setup
    other_project = tmp_path / "other-project"
    other_project.mkdir()
    other_workspace = platform.workspaces.attach(other_project)
    service.link_workspace(organization.id, other_workspace.id)
    sibling_role = service.create_role(organization.id, "Adjacent responsibility")
    foreign_org = service.create("Independent organization", workspace_id=workspace.id)
    foreign_role = service.create_role(foreign_org.id, "External responsibility")
    source = service.create_task(role.id, workspace.id, "Current organization delivery", ["acceptance"])
    foreign_source = service.create_task(foreign_role.id, workspace.id, "Other organization delivery", ["acceptance"])
    targets = {
        "local": service.create_task(role.id, workspace.id, "Local consumer", ["acceptance"], dependencies=[source.id]),
        "sibling": service.create_task(sibling_role.id, workspace.id, "Other Role consumer", ["acceptance"], dependencies=[source.id]),
        "other_workspace": service.create_task(role.id, other_workspace.id, "Other project consumer", ["acceptance"], dependencies=[source.id]),
        "foreign": service.create_task(foreign_role.id, workspace.id, "Other organization consumer", ["acceptance"], dependencies=[foreign_source.id]),
    }
    agent = service.register(organization.id, workspace.id, "manual")
    lease = service.acquire(agent.id, role.id)
    foreign_agent = service.register(foreign_org.id, workspace.id, "manual")
    foreign_lease = service.acquire(foreign_agent.id, foreign_role.id)
    # Claim both source tasks before delivery; completion never refreshes consumer queues incidentally.
    execution = service.claim(lease.id, lease.token, source.id)
    foreign_execution = service.claim(foreign_lease.id, foreign_lease.token, foreign_source.id)
    service.finish(execution.id, lease.token, "done", {"acceptance": "Actual local-test evidence for current organization"})
    service.finish(foreign_execution.id, foreign_lease.token, "done", {"acceptance": "Actual local-test evidence for independent organization"})
    assert all(platform.tasks.get(task.id).status == "pending" for task in targets.values())
    yield platform, service, workspace, role, lease, targets


@pytest.mark.parametrize("operation", ["queue", "claim", "adopt", "requeue"])
def test_refresh_only_changes_the_operation_role_and_workspace(pending_scopes, operation):
    platform, service, workspace, role, lease, targets = pending_scopes
    before = {name: platform.tasks.get(task.id) for name, task in targets.items()}
    if operation == "queue":
        queue = service.queue(role.id)
        assert next(item for item in queue if item["id"] == targets["local"].id)["status"] == "ready"
    elif operation == "claim":
        execution = service.claim(lease.id, lease.token, targets["local"].id)
        assert execution.task_id == targets["local"].id
    elif operation == "adopt":
        legacy = platform.tasks.create(workspace.id, "Explicit migration", acceptance=["acceptance"])
        assert service.adopt_task(legacy.id, role.id).status == "ready"
    else:
        retry = service.create_task(role.id, workspace.id, "Explicit recovery", ["acceptance"])
        service.cancel_task(retry.id)
        assert service.requeue(retry.id, reason="Explicit local-test recovery").status == "ready"
    assert platform.tasks.get(targets["local"].id).status == ("running" if operation == "claim" else "ready")
    # Role queues cover associated projects; single-project claim/import/recovery never touches another project.
    if operation == "queue":
        assert platform.tasks.get(targets["other_workspace"].id).status == "ready"
    else:
        assert platform.tasks.get(targets["other_workspace"].id) == before["other_workspace"]
    for name in ("sibling", "foreign"):
        assert platform.tasks.get(targets[name].id) == before[name]
    # Lazy refresh loses no work; consumers become ready through their own queues.
    for name in ("sibling", "foreign", "other_workspace"):
        owner = targets[name].owner_role_id
        item = next(item for item in service.queue(owner) if item["id"] == targets[name].id)
        assert item["status"] == "ready"


def test_cli_queue_reads_the_same_projection_and_only_refreshes_its_role(pending_scopes):
    platform, _, _, role, _, targets = pending_scopes
    unchanged = {name: platform.tasks.get(targets[name].id) for name in ("sibling", "foreign")}
    result = subprocess.run(
        [sys.executable, "-m", "praxismesh", "--data-home", str(platform.store.home),
         "org", "task", "list", role.id],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    queue = json.loads(result.stdout)
    for name in ("local", "other_workspace"):
        item = next(item for item in queue if item["id"] == targets[name].id)
        assert item["status"] == "ready"
        assert item["owner_role_id"] == item["role_id"] == role.id
        assert item["human"] is False
        assert item["progress"] == {}
    assert {name: platform.tasks.get(targets[name].id) for name in unchanged} == unchanged


def test_readonly_queue_does_not_refresh_pending_dependencies(pending_scopes):
    platform, service, _, role, _, targets = pending_scopes
    before = {name: platform.tasks.get(task.id) for name, task in targets.items()}
    changes = platform.store.connection.total_changes
    queue = service.queue(role.id, refresh=False)
    assert next(item for item in queue if item["id"] == targets["local"].id)["status"] == "pending"
    assert platform.store.connection.total_changes == changes
    assert {name: platform.tasks.get(task.id) for name, task in targets.items()} == before


@pytest.mark.parametrize("refresh", [None, 0, 1, "false"])
def test_invalid_refresh_does_not_enter_a_transaction(setup, refresh):
    platform, service, _, _, role = setup
    statements = []
    platform.store.connection.set_trace_callback(statements.append)
    try:
        with pytest.raises(ValueError, match="refresh"):
            service.queue(role.id, refresh=refresh)
    finally:
        platform.store.connection.set_trace_callback(None)
    assert statements == []
