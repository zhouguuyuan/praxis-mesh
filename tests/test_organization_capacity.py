"""Lifecycle capacity queries valid appointments only, without full organization projections."""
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
        organization = service.create("Capacity query", workspace_id=workspace.id)
        role = service.create_role(organization.id, "Target responsibility", capacity=2)
        other_role = service.create_role(organization.id, "Other responsibility", capacity=3)
        yield platform, service, now, workspace, organization, role, other_role


def test_role_full_uses_one_count_query_and_respects_capacity_boundary(world):
    platform, service, _now, workspace, _organization, role, _other_role = world
    lifecycle = platform.organization_lifecycle
    agent = service.register(role.organization_id, workspace.id, "manual")

    statements = []
    platform.store.connection.set_trace_callback(statements.append)
    try:
        assert lifecycle._role_full(role) is False
    finally:
        platform.store.connection.set_trace_callback(None)
    assert len(statements) == 1
    assert statements[0].lstrip().upper().startswith("SELECT COUNT(*)")

    service.acquire(agent.id, role.id, ttl=60)
    assert lifecycle._role_full(role) is False
    second = service.register(role.organization_id, workspace.id, "manual")
    service.acquire(second.id, role.id, ttl=60)
    assert lifecycle._role_full(role) is True


def test_role_full_counts_switching_and_filters_role_status_and_expiry(world):
    platform, service, now, workspace, _organization, role, other_role = world
    lifecycle = platform.organization_lifecycle

    active_agent = service.register(role.organization_id, workspace.id, "manual")
    active = service.acquire(active_agent.id, role.id, ttl=60)
    switching_agent = service.register(role.organization_id, workspace.id, "manual")
    switching = service.acquire(switching_agent.id, role.id, ttl=60)

    expired_agent = service.register(role.organization_id, workspace.id, "manual")
    expired = service.acquire(expired_agent.id, other_role.id, ttl=60)
    inactive_agent = service.register(role.organization_id, workspace.id, "manual")
    inactive = service.acquire(inactive_agent.id, other_role.id, ttl=60)
    other_agent = service.register(role.organization_id, workspace.id, "manual")
    other = service.acquire(other_agent.id, other_role.id, ttl=60)

    with platform.store.transaction() as db:
        db.execute("UPDATE appointments SET status='switching' WHERE id=?", (switching.id,))
        # Synthetic historical boundaries still preserve per-Role token uniqueness.
        db.execute("UPDATE appointments SET role_id=?,token=?,expires_at=? WHERE id=?",
                   (role.id, switching.token + 1, now[0], expired.id))
        db.execute("UPDATE appointments SET role_id=?,token=?,status='released' WHERE id=?",
                   (role.id, switching.token + 2, inactive.id))

    assert lifecycle._role_full(service.get_role(role.id)) is True
    assert service.get_appointment(active.id).status == "active"
    assert service.get_appointment(switching.id).status == "switching"
    assert service.get_appointment(other.id).role_id == other_role.id

    with platform.store.transaction() as db:
        db.execute("UPDATE roles SET capacity=3 WHERE id=?", (role.id,))
    assert lifecycle._role_full(service.get_role(role.id)) is False


@pytest.mark.parametrize("explicit_role", [False, True])
def test_failed_role_selection_does_not_snapshot_or_refresh_queue(world, monkeypatch, explicit_role):
    platform, service, _now, workspace, _organization, role, _other_role = world
    lifecycle = platform.organization_lifecycle
    for _ in range(role.capacity):
        occupant = service.register(role.organization_id, workspace.id, "manual")
        service.acquire(occupant.id, role.id)
    work = service.create_task(role.id, workspace.id, "Keep unclaimed tasks when seats are full", ["acceptance"])
    newcomer = service.register(role.organization_id, workspace.id, "manual")
    changes = platform.store.connection.total_changes

    monkeypatch.setattr(service, "snapshot", lambda *_args, **_kwargs: pytest.fail("Must not read full snapshot"))
    monkeypatch.setattr(service, "queue", lambda *_args, **_kwargs: pytest.fail("Must not refresh Role queue"))

    result = lifecycle._select(newcomer, [(role, {"id": work.id})],
                               human_role_id=role.id if explicit_role else None)

    assert result.reason == "roles_unavailable"
    assert result.appointment is None
    assert platform.store.connection.total_changes == changes
