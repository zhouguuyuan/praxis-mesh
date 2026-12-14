"""Independent SQLite connections verify appointment exclusivity/generations/session-free persistence."""
from concurrent.futures import ThreadPoolExecutor
import threading

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        service = platform.organization
        org = service.create("Persistent organization", workspace_id=workspace.id)
        role = service.create_role(org.id, "Research", purpose="Persistent research responsibility")
        first = service.register(org.id, workspace.id, "fixture-runtime")
        second = service.register(org.id, workspace.id, "fixture-runtime")
        yield platform, org, workspace, role, first, second


def race_acquisitions(home, pairs):
    """Each worker opens its own connection, not passing through one Python object lock."""
    barrier = threading.Barrier(len(pairs))

    def acquire(pair):
        with Platform(home) as platform:
            barrier.wait(timeout=10)
            try:
                appointment = platform.organization.acquire(*pair, ttl=60)
                return "acquired", appointment
            except (ValueError, PermissionError) as exc:
                return "rejected", str(exc)

    with ThreadPoolExecutor(max_workers=len(pairs)) as workers:
        return list(workers.map(acquire, pairs))


def test_independent_connections_compete_for_one_role(organization):
    platform, _, _, role, first, second = organization
    results = race_acquisitions(platform.store.home, [(first.id, role.id), (second.id, role.id)])
    assert sorted(status for status, _ in results) == ["acquired", "rejected"]
    winner = next(value for status, value in results if status == "acquired")
    assert winner.role_id == role.id
    active = platform.store.connection.execute(
        "SELECT agent_id FROM appointments WHERE role_id=? AND status='active'", (role.id,),
    ).fetchall()
    assert [row[0] for row in active] == [winner.agent_id]


def test_independent_connections_compete_for_one_agent(organization):
    platform, org, _, role, first, _ = organization
    other = platform.organization.create_role(org.id, "Developer", purpose="Implement")
    results = race_acquisitions(platform.store.home, [(first.id, role.id), (first.id, other.id)])
    assert sorted(status for status, _ in results) == ["acquired", "rejected"]
    active = platform.store.connection.execute(
        "SELECT role_id FROM appointments WHERE agent_id=? AND status='active'", (first.id,),
    ).fetchall()
    assert len(active) == 1
    assert active[0][0] in {role.id, other.id}


def test_independent_claims_do_not_duplicate_execution_with_two_seats(organization):
    platform, org, workspace, _, first, second = organization
    service = platform.organization
    role = service.create_role(org.id, "Parallel Research", purpose="Explicitly expanded seats", capacity=2)
    appointments = [service.acquire(agent.id, role.id) for agent in (first, second)]
    task = service.create_task(role.id, workspace.id, "Claim only once", acceptance=("Only active execution",))
    barrier = threading.Barrier(2)

    def claim(appointment):
        with Platform(platform.store.home) as connection:
            barrier.wait(timeout=10)
            try:
                execution = connection.organization.claim(appointment.id, appointment.token, task.id)
                return "claimed", execution
            except (ValueError, PermissionError) as exc:
                return "rejected", str(exc)

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(claim, appointments))
    assert sorted(status for status, _ in results) == ["claimed", "rejected"]
    rows = platform.store.connection.execute(
        "SELECT agent_id FROM executions WHERE task_id=? AND status='running'", (task.id,),
    ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] in {first.id, second.id}


def test_expired_appointment_cannot_renew_release_or_checkpoint(organization):
    platform, _, workspace, role, first, second = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    old = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "Preserve existing artifacts", acceptance=("Artifacts recoverable",))
    execution = service.claim(old.id, old.token, task.id)
    progress = {"progress": "Existing results", "artifacts": ["partial.py"], "pending_actions": ["Continue verification"]}
    service.checkpoint(execution.id, old.token, progress)
    now[0] += 11
    replacement = service.acquire(second.id, role.id, ttl=60)
    assert replacement.token > old.token
    for operation in (
        lambda: service.heartbeat(old.id, old.token),
        lambda: service.release(old.id, old.token),
        lambda: service.checkpoint(execution.id, old.token, {"progress": "Expired write"}),
    ):
        with pytest.raises(PermissionError):
            operation()
    # Stale requests cannot revoke successor leases; new appointments still renew.
    renewed = service.heartbeat(replacement.id, replacement.token)
    assert renewed.id == replacement.id
    assert service.get_execution(execution.id).checkpoint == progress


def test_lease_is_invalid_at_expiry_even_without_successor(organization):
    platform, _, workspace, role, first, _ = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    appointment = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "Expired appointments cannot claim", acceptance=("Reject expired execution",))
    now[0] = appointment.expires_at
    with pytest.raises(PermissionError):
        service.heartbeat(appointment.id, appointment.token)
    with pytest.raises(PermissionError):
        service.claim(appointment.id, appointment.token, task.id)


def test_task_takeover_preserves_role_and_checkpoint(organization):
    platform, _, workspace, role, first, second = organization
    now = [1000.0]
    service = type(platform.organization)(platform.store, clock=lambda: now[0])
    old = service.acquire(first.id, role.id, ttl=10)
    task = service.create_task(role.id, workspace.id, "Continue after interruption", acceptance=("Preserve progress",))
    execution = service.claim(old.id, old.token, task.id)
    service.checkpoint(execution.id, old.token, {"artifacts": ["partial.txt"], "next": "Continue from checkpoint"})
    now[0] += 11
    current = service.acquire(second.id, role.id, ttl=60)
    resumed = service.claim(current.id, current.token, task.id)
    assert resumed.id != execution.id
    assert resumed.task_id == task.id
    assert resumed.agent_id == second.id
    assert platform.tasks.get(task.id).owner_role_id == role.id
    # New Execution records cannot substitute recovery or clear traceable old artifacts.
    interrupted = service.get_execution(execution.id)
    assert interrupted.status == "interrupted"
    assert interrupted.checkpoint["artifacts"] == ["partial.txt"]
    assert platform.tasks.get(task.id).progress["next"] == "Continue from checkpoint"


def test_role_tasks_memory_survive_platform_restart_without_agents(tmp_path):
    home = tmp_path / "state"
    project = tmp_path / "project"
    project.mkdir()
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        service = platform.organization
        org = service.create("Persist without online Agents", workspace_id=workspace.id)
        role = service.create_role(org.id, "Research", purpose="Long-term responsibility")
        task = service.create_task(role.id, workspace.id, "Wait for future appointee", acceptance=("Successor can claim",))
        memory = service.remember(org.id, "role", role.id, "Verified specialist knowledge", source="experiment:001")
        assert platform.store.connection.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
    with Platform(home) as platform:
        service = platform.organization
        queue = service.queue(role.id)
        assert next(item for item in queue if item["id"] == task.id)["role_id"] == role.id
        memories = service.memories(org.id, "role", role.id)
        assert any(item.id == memory.id and item.content == "Verified specialist knowledge" for item in memories)
        assert platform.store.connection.execute("SELECT count(*) FROM agents").fetchone()[0] == 0
        agent = service.register(org.id, workspace.id, "fixture-runtime")
        appointment = service.acquire(agent.id, role.id)
        execution = service.claim(appointment.id, appointment.token, task.id)
        assert execution.task_id == task.id


def test_fencing_generation_survives_store_reopen(organization):
    platform, _, _, role, first, second = organization
    original = platform.organization.acquire(first.id, role.id)
    platform.organization.release(original.id, original.token)
    with Platform(platform.store.home) as reopened:
        replacement = reopened.organization.acquire(second.id, role.id)
        assert replacement.token > original.token
        with pytest.raises(PermissionError):
            reopened.organization.heartbeat(original.id, original.token)


def test_failed_switch_keeps_original_appointment(organization):
    platform, org, _, role, first, second = organization
    service = platform.organization
    target = service.create_role(org.id, "Developer", purpose="Implement")
    original = service.acquire(first.id, role.id)
    occupied = service.acquire(second.id, target.id)
    with pytest.raises((ValueError, PermissionError)):
        service.switch(first.id, target.id)
    assert service.heartbeat(original.id, original.token).id == original.id
    assert service.heartbeat(occupied.id, occupied.token).id == occupied.id
