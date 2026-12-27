"""Memory updates compare valid old rows so two clients cannot silently fork conflicting versions."""
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create("Memory update", workspace_id=workspace.id)
        role = service.create_role(org.id, "Ongoing responsibility")
        agent = service.register(org.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, "Continue specialist work", ["Preserve current knowledge"])
        execution = service.claim(lease.id, lease.token, task.id)
        owners = {"organization": org.id, "workspace": workspace.id, "role": role.id,
                  "task": task.id, "agent": agent.id}
        yield platform, service, org, role, lease, execution, owners


@pytest.mark.parametrize("scope", ["organization", "workspace", "role", "task", "agent"])
def test_stale_replacement_cannot_fork_active_memory_or_instructions(world, scope):
    _, service, org, _, lease, execution, owners = world
    original = service.remember(org.id, scope, owners[scope], "Old directive", "human:old", kind="instruction")
    current = service.remember(org.id, scope, owners[scope], "Current active directive", "human:current",
                               kind="instruction", supersedes=original.id)
    with pytest.raises(ValueError, match="invalid or superseded"):
        service.remember(org.id, scope, owners[scope], "Conflicting stale-page directive", "human:stale",
                         kind="instruction", supersedes=original.id)
    assert [memory.id for memory in service.memories(org.id, scope, owners[scope])] == [current.id]
    instructions = service.build_context(execution.id, lease.token)["instructions"]
    assert [record["id"] for record in instructions] == [current.id]
    assert service._row("organization_memories", original.id)["valid"] == 0
    assert service._row("organization_memories", current.id)["supersedes"] == original.id


def test_explicitly_invalidated_memory_requires_new_record_not_stale_replacement(world):
    _, service, org, role, _, _, _ = world
    original = service.remember(org.id, "role", role.id, "Withdrawn conclusion", "experiment:old")
    service.invalidate_memory(org.id, original.id)
    with pytest.raises(ValueError, match="invalid or superseded"):
        service.remember(org.id, "role", role.id, "Stale-page revision", "experiment:stale", supersedes=original.id)
    assert service.memories(org.id, "role", role.id) == []
    fresh = service.remember(org.id, "role", role.id, "New independently obtained evidence", "experiment:new")
    assert fresh.supersedes is None
    assert service.memories(org.id, "role", role.id) == [fresh]


def test_two_connections_replace_one_memory_with_exactly_one_winner(world):
    platform, service, org, role, _, _, _ = world
    original = service.remember(org.id, "role", role.id, "Old conclusion for concurrent update", "experiment:baseline")
    barrier = threading.Barrier(2)

    def update(content):
        with Platform(platform.store.home) as connection:
            barrier.wait(timeout=10)
            try:
                return connection.organization.remember(
                    org.id, "role", role.id, content, "experiment:concurrent", supersedes=original.id,
                )
            except ValueError as exc:
                assert "invalid" in str(exc) or "superseded" in str(exc)
                return None

    with ThreadPoolExecutor(max_workers=2) as workers:
        results = list(workers.map(update, ["First client conclusion", "Second client conclusion"]))
    winners = [result for result in results if result is not None]
    assert len(winners) == 1
    assert service.memories(org.id, "role", role.id) == winners
    assert platform.store.connection.execute(
        "SELECT count(*) FROM organization_memories WHERE supersedes=?", (original.id,),
    ).fetchone()[0] == 1
    assert platform.store.connection.execute("SELECT count(*) FROM organization_memory_fts").fetchone()[0] == 2
    # Valid successors can update further; provenance/content persist across reopen.
    next_version = service.remember(org.id, "role", role.id, "Latest conclusion after further verification", "experiment:next",
                                    supersedes=winners[0].id)
    with Platform(platform.store.home) as restarted:
        assert restarted.organization.memories(org.id, "role", role.id) == [next_version]
        assert restarted.organization._row("organization_memories", winners[0].id)["supersedes"] == original.id


def test_replacement_cannot_cross_owner_and_does_not_invalidate_other_role(world):
    platform, service, org, role, _, _, _ = world
    other = service.create_role(org.id, "Other responsibility")
    original = service.remember(org.id, "role", role.id, "Specialist knowledge", "experiment:original")
    before = platform.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0]
    with pytest.raises(ValueError, match="same memory ownership"):
        service.remember(org.id, "role", other.id, "Unexpected cross-role replacement", "experiment:invalid", supersedes=original.id)
    assert service.memories(org.id, "role", role.id) == [original]
    assert platform.store.connection.execute("SELECT count(*) FROM organization_memories").fetchone()[0] == before
