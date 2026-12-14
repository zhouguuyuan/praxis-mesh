"""Capacity changes count unexpired appointments, never delete history/claim cleanup through downsizing."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        now = [1000.0]
        service = platform.organization
        service.clock = lambda: now[0]
        workspace = platform.workspaces.attach(project)
        organization = service.create("Capacity evolution", workspace_id=workspace.id)
        role = service.create_role(organization.id, "Delivery", capacity=2)
        yield platform, service, now, workspace, organization, role


def make_appointment(world, *, reservation=False, ttl=10):
    platform, service, _, workspace, organization, role = world
    agent = service.register(organization.id, workspace.id, "manual")
    execution = None
    if reservation:
        previous = service.create_role(organization.id, "Role pending cleanup")
        lease = service.acquire(agent.id, previous.id)
        task = service.create_task(previous.id, workspace.id, "Preserve unfinished artifacts", ["Confirm existing artifacts"])
        execution = service.claim(lease.id, lease.token, task.id)
        service.checkpoint(execution.id, lease.token, {"artifacts": ["partial.txt"]})
        service.internal(execution.id, lease.token, "native-child")
        appointment = service.switch(agent.id, role.id, ttl=ttl)
        assert appointment.status == "switching"
        assert service.get_execution(execution.id).cleanup == "unknown"
    else:
        appointment = service.acquire(agent.id, role.id, ttl=ttl)
    return appointment, execution


@pytest.mark.parametrize("reservation", [False, True], ids=["active", "switching"])
def test_resize_ignores_expired_seats_without_claiming_cleanup(world, reservation):
    platform, service, now, workspace, organization, role = world
    expired, execution = make_appointment(world, reservation=reservation)
    other = service.register(organization.id, workspace.id, "manual")
    live = service.acquire(other.id, role.id, ttl=60)
    now[0] = expired.expires_at

    resized = platform.organization_evolution.resize(role.id, 1)

    assert resized.capacity == 1
    assert service.heartbeat(live.id, live.token).status == "active"
    # Downsizing neither reaps leases nor claims child cleanup, and leaves appointment history intact.
    assert service.get_appointment(expired.id) == expired
    with pytest.raises(PermissionError):
        service.heartbeat(expired.id, expired.token)
    if execution is not None:
        saved = service.get_execution(execution.id)
        assert saved.status == "interrupted" and saved.cleanup == "unknown"
        assert saved.checkpoint["artifacts"] == ["partial.txt"]
        assert len(service.executions(task_id=execution.task_id)) == 1

    # New capacity immediately limits acquisition; ignoring expired seats cannot oversell.
    newcomer = service.register(organization.id, workspace.id, "manual")
    with pytest.raises(ValueError, match="seats"):
        service.acquire(newcomer.id, role.id)
    with Platform(platform.store.home) as reopened:
        assert reopened.organization.get_role(role.id).capacity == 1


@pytest.mark.parametrize("reservation", [False, True], ids=["active", "switching"])
def test_resize_preserves_unexpired_seats_and_reservations(world, reservation):
    platform, service, now, workspace, organization, role = world
    first, _ = make_appointment(world, reservation=reservation)
    other = service.register(organization.id, workspace.id, "manual")
    second = service.acquire(other.id, role.id, ttl=60)
    now[0] = first.expires_at - 1
    before = platform.store.connection.execute("SELECT count(*) FROM events").fetchone()[0]

    with pytest.raises(ValueError, match="below active appointments"):
        platform.organization_evolution.resize(role.id, 1)

    assert service.get_role(role.id).capacity == 2
    assert service.get_appointment(first.id) == first
    assert service.get_appointment(second.id) == second
    assert platform.store.connection.execute("SELECT count(*) FROM events").fetchone()[0] == before


def test_resize_ignores_all_expired_seats_without_reaping_other_roles(world):
    platform, service, now, workspace, organization, role = world
    first, _ = make_appointment(world)
    other = service.register(organization.id, workspace.id, "manual")
    second = service.acquire(other.id, role.id, ttl=10)
    unrelated_role = service.create_role(organization.id, "Unrelated responsibility")
    unrelated_agent = service.register(organization.id, workspace.id, "manual")
    unrelated = service.acquire(unrelated_agent.id, unrelated_role.id, ttl=10)
    now[0] = first.expires_at

    assert platform.organization_evolution.resize(role.id, 1).capacity == 1

    for appointment in (first, second, unrelated):
        assert service.get_appointment(appointment.id) == appointment
    assert service.get_agent(unrelated_agent.id).lifecycle == "alive"
