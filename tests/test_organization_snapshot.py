"""Organization snapshots share SQLite read views, not implicit dependency refresh/write transactions."""
import json
import subprocess
import sys

import pytest

from praxismesh.core.store import Store
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        organization = service.create("Before reading", workspace_id=workspace.id)
        role = service.create_role(organization.id, "Project", purpose="Role before reading")
        source = service.create_task(role.id, workspace.id, "Deliver first", ["acceptance"])
        waiting = service.create_task(role.id, workspace.id, "Wait for queue refresh", ["acceptance"], dependencies=[source.id])
        agent = service.register(organization.id, workspace.id, "manual")
        lease = service.acquire(agent.id, role.id)
        execution = service.claim(lease.id, lease.token, source.id)
        service.finish(execution.id, lease.token, "done", {"acceptance": "Actual caller attestation in local tests"})
        assert platform.tasks.get(waiting.id).status == "pending"
        yield platform, service, organization, role, waiting


def test_snapshot_does_not_refresh_tasks_or_open_a_write_transaction(scope):
    platform, service, organization, _, waiting = scope
    statements = []
    changes = platform.store.connection.total_changes
    platform.store.connection.set_trace_callback(statements.append)
    try:
        snapshot = service.snapshot(organization.id)
    finally:
        platform.store.connection.set_trace_callback(None)
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert platform.tasks.get(waiting.id).status == "pending"
    assert platform.store.connection.total_changes == changes
    assert not platform.store.connection.in_transaction
    assert not any(statement.lstrip().upper().startswith(("UPDATE", "INSERT", "DELETE", "BEGIN IMMEDIATE"))
                   for statement in statements)
    assert set(snapshot) == {"organization", "roles", "agents", "appointments", "tasks", "messages", "memories", "directives"}
    # Consumer queues advance satisfied dependencies; reading snapshots never substitutes that explicit step.
    assert next(task for task in service.queue(waiting.owner_role_id) if task["id"] == waiting.id)["status"] == "ready"


def test_cli_snapshot_returns_persisted_state_without_refreshing_it(scope):
    platform, _, organization, _, waiting = scope
    before = platform.tasks.get(waiting.id)
    result = subprocess.run(
        [sys.executable, "-m", "praxismesh", "--data-home", str(platform.store.home),
         "org", "snapshot", organization.id],
        capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    snapshot = json.loads(result.stdout)
    assert snapshot["organization"]["id"] == organization.id
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert platform.tasks.get(waiting.id) == before


def test_snapshot_works_with_sqlite_query_only_enabled(scope):
    platform, service, organization, _, waiting = scope
    platform.store.connection.execute("PRAGMA query_only=ON")
    try:
        snapshot = service.snapshot(organization.id)
    finally:
        platform.store.connection.execute("PRAGMA query_only=OFF")
    assert snapshot["organization"]["id"] == organization.id
    assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
    assert not platform.store.connection.in_transaction


def test_snapshot_keeps_one_committed_view_while_wal_writer_commits(scope, monkeypatch):
    platform, service, organization, role, _ = scope
    read_roles = service.roles
    with Store(platform.store.home) as writer:
        writer.connection.execute("PRAGMA busy_timeout=200")

        def commit_between_reads(org_id):
            with writer.transaction() as db:
                db.execute("UPDATE organizations SET name=? WHERE id=?", ("New name during read", organization.id))
                db.execute("UPDATE roles SET purpose=? WHERE id=?", ("New Role during read", role.id))
                Store.emit(db, "snapshot.fixture_changed", payload={"organization_id": organization.id})
            return read_roles(org_id)

        monkeypatch.setattr(service, "roles", commit_between_reads)
        snapshot = service.snapshot(organization.id)
    assert snapshot["organization"]["name"] == organization.name
    assert snapshot["roles"][0]["purpose"] == role.purpose
    # Independent connection actually committed; this connection sees it only after snapshot ends.
    assert service.get(organization.id).name == "New name during read"
    assert service.get_role(role.id).purpose == "New Role during read"
    assert not platform.store.connection.in_transaction


def test_snapshot_can_read_while_another_connection_holds_the_writer(scope):
    platform, service, organization, _, _ = scope
    platform.store.connection.execute("PRAGMA busy_timeout=200")
    with Store(platform.store.home) as writer, writer.transaction() as db:
        db.execute("UPDATE organizations SET name=? WHERE id=?", ("Not yet committed", organization.id))
        snapshot = service.snapshot(organization.id)
        assert snapshot["organization"]["name"] == organization.name
        assert writer.connection.in_transaction
    assert service.get(organization.id).name == "Not yet committed"


def test_snapshot_joins_existing_transaction_without_committing_it(scope):
    platform, service, organization, _, waiting = scope
    with pytest.raises(RuntimeError, match="owner rollback"), platform.store.transaction() as db:
        db.execute("UPDATE organizations SET name=? WHERE id=?", ("Uncommitted caller state", organization.id))
        snapshot = service.snapshot(organization.id)
        assert snapshot["organization"]["name"] == "Uncommitted caller state"
        assert next(task for task in snapshot["tasks"] if task["id"] == waiting.id)["status"] == "pending"
        assert platform.store.connection.in_transaction
        Store.emit(db, "snapshot.must_rollback", workspace_id="fixture")
        raise RuntimeError("owner rollback")
    assert service.get(organization.id).name == organization.name
    assert platform.store.events("fixture") == []
    assert not platform.store.connection.in_transaction


def test_snapshot_failure_closes_its_own_read_transaction(scope, monkeypatch):
    platform, service, organization, _, _ = scope

    def failed_projection(_):
        raise RuntimeError("projection failed")

    with monkeypatch.context() as patch:
        patch.setattr(service, "roles", failed_projection)
        with pytest.raises(RuntimeError, match="projection failed"):
            service.snapshot(organization.id)
    assert not platform.store.connection.in_transaction
    assert service.snapshot(organization.id)["organization"]["id"] == organization.id
    with pytest.raises(ValueError):
        service.snapshot("missing")
    assert not platform.store.connection.in_transaction
