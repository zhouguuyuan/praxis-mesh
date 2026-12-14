"""Automatic startup skips unsafe old work; explicit task selection still rejects strictly."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def queue(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        org = service.create("Startup availability", workspace_id=workspace.id)
        role = service.create_role(org.id, "Delivery")
        agent = service.register(org.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        old = service.create_task(role.id, workspace.id, "Old resources await verification", ("Verifiable artifacts",), priority=100)
        execution = service.claim(lease.id, lease.token, old.id)
        service.checkpoint(execution.id, lease.token, {"artifacts": ["partial.txt"]})
        child = service.internal(execution.id, lease.token, "unconfirmed-child")
        service.release(lease.id, lease.token)
        yield platform, workspace, org, role, old, execution, child


@pytest.mark.parametrize("explicit_role", [False, True], ids=["automatic-role", "selected-role"])
def test_start_skips_unclean_task_without_discarding_progress(queue, explicit_role):
    platform, workspace, org, role, old, execution, child = queue
    service = platform.organization
    ready = service.create_task(role.id, workspace.id, "Independent ready work", ("Verifiable artifacts",))
    options = {"human_role_id": role.id} if explicit_role else {}
    selected = platform.organization_lifecycle.start(workspace.root, "manual", org_id=org.id, **options)
    assert selected.reason == "claimed" and selected.execution.task_id == ready.id
    assert selected.appointment.role_id == role.id
    assert platform.tasks.get(old.id).status == "interrupted"
    assert service.get_execution(execution.id).cleanup == "unknown"
    assert service.get_execution(execution.id).checkpoint == {"artifacts": ["partial.txt"]}
    assert service._row("internal_executors", child["id"])["status"] == "active"
    assert platform.tasks.runs(ready.id) == []


def test_start_preserves_global_priority_after_skipping_an_unsafe_task(queue):
    platform, workspace, org, role, old, execution, _child = queue
    service = platform.organization
    low = service.create_task(role.id, workspace.id, "Lower priority in same Role", ("Verifiable artifacts",), priority=1)
    other = service.create_role(org.id, "Another ongoing responsibility")
    higher = service.create_task(other.id, workspace.id, "Higher priority across Roles", ("Verifiable artifacts",), priority=50)
    selected = platform.organization_lifecycle.start(workspace.root, "manual", org_id=org.id)
    assert selected.execution.task_id == higher.id
    assert selected.appointment.role_id == other.id
    assert platform.tasks.get(low.id).status == "ready"
    assert platform.tasks.get(old.id).status == "interrupted"
    assert service.get_execution(execution.id).cleanup == "unknown"


@pytest.mark.parametrize("explicit_role", [False, True], ids=["automatic-role", "selected-role"])
def test_start_with_only_unclean_work_returns_idle_without_new_execution(queue, explicit_role):
    platform, workspace, org, role, old, execution, _child = queue
    options = {"human_role_id": role.id} if explicit_role else {}
    selected = platform.organization_lifecycle.start(workspace.root, "manual", org_id=org.id, **options)
    assert selected.execution is None and selected.agent.work_status == "idle"
    if explicit_role:
        assert selected.appointment.role_id == role.id
        assert selected.appointment.status == "active"
    else:
        assert selected.appointment is None
    assert [item.id for item in platform.organization.executions(task_id=old.id)] == [execution.id]
    assert platform.tasks.get(old.id).status == "interrupted"


@pytest.mark.parametrize("explicit_role", [False, True], ids=["automatic-role", "selected-role"])
def test_explicit_task_is_not_silently_substituted_and_keeps_no_hidden_appointment(queue, explicit_role):
    platform, workspace, org, role, old, execution, _child = queue
    service = platform.organization
    ready = service.create_task(role.id, workspace.id, "Cannot impersonate specified task", ("Verifiable artifacts",))
    options = {"human_role_id": role.id} if explicit_role else {}
    with pytest.raises(ValueError, match="cleanup"):
        platform.organization_lifecycle.start(workspace.root, "manual", org_id=org.id,
                                              human_task_id=old.id, **options)
    assert platform.tasks.get(ready.id).status == "ready"
    assert [item.id for item in service.executions(task_id=old.id)] == [execution.id]
    assert not any(item["status"] in {"active", "switching"}
                   for item in service.snapshot(org.id)["appointments"])


@pytest.mark.parametrize("explicit_role", [False, True], ids=["automatic-role", "selected-role"])
def test_unknown_claim_failure_is_not_hidden_as_queue_contention(queue, monkeypatch, explicit_role):
    platform, workspace, org, role, _old, _execution, _child = queue
    options = {"human_role_id": role.id} if explicit_role else {}

    def broken_claim(*args, **kwargs):
        raise ValueError("unrelated producer failure")

    monkeypatch.setattr(platform.organization, "claim", broken_claim)
    with pytest.raises(ValueError, match="unrelated producer failure"):
        platform.organization_lifecycle.start(workspace.root, "manual", org_id=org.id, **options)
    assert not any(item["status"] in {"active", "switching"}
                   for item in platform.organization.snapshot(org.id)["appointments"])


def test_two_startups_skip_unknown_cleanup_and_claim_distinct_tasks(queue):
    platform, workspace, org, role, old, execution, _child = queue
    platform.organization_evolution.resize(role.id, 2)
    ready = [platform.organization.create_task(role.id, workspace.id, goal, ("Verifiable artifacts",))
             for goal in ("Independent work one", "Independent work two")]
    barrier = threading.Barrier(2)

    def start():
        with Platform(platform.store.home) as worker:
            barrier.wait(timeout=10)
            return worker.organization_lifecycle.start(workspace.root, "manual", org_id=org.id)

    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(start) for _ in range(2)]
        selected = [future.result(timeout=20) for future in futures]
    assert {item.execution.task_id for item in selected} == {item.id for item in ready}
    assert len({item.agent.id for item in selected}) == 2
    assert len({item.appointment.id for item in selected}) == 2
    assert platform.tasks.get(old.id).status == "interrupted"
    assert platform.organization.get_execution(execution.id).cleanup == "unknown"
