"""Lazy automation schema initialization neither owns caller transactions nor caches uncommitted migrations."""
import sqlite3
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh import automation
from praxismesh.core.store import Store
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as platform:
        workspace = platform.workspaces.attach(project)
        yield platform, workspace


def objects(store):
    return [tuple(row) for row in store.connection.execute(
        "SELECT type,name FROM sqlite_master WHERE name LIKE 'automation_%' "
        "OR name='initialization_must_rollback' ORDER BY type,name")]


def break_schema(monkeypatch):
    schema = automation.SCHEMA
    monkeypatch.setattr(automation, "SCHEMA", schema + """
        CREATE TABLE initialization_must_rollback(value TEXT);
        SELECT * FROM missing_automation_init_source;
    """)
    return schema


@pytest.mark.parametrize("prepared", [False, True])
def test_constructor_does_not_commit_callers_transaction(scope, prepared):
    platform, workspace = scope
    store = platform.store
    if prepared:
        automation.AutomationService(store)
    before = objects(store)
    before_events = platform.events(workspace.id)
    with pytest.raises(RuntimeError, match="owner rollback"), store.transaction() as db:
        db.execute("UPDATE workspaces SET status='archived' WHERE id=?", (workspace.id,))
        Store.emit(db, "initialization.must_rollback", workspace_id=workspace.id)
        platform.automation()
        assert store.connection.in_transaction
        raise RuntimeError("owner rollback")
    assert platform.workspaces.get(workspace.id).status == workspace.status
    assert platform.events(workspace.id) == before_events
    assert objects(store) == before
    assert not store.connection.in_transaction
    # An in-memory initialized flag must not skip DDL that was just rolled back.
    automation.AutomationService(store)
    assert len(objects(store)) == 4


def test_failed_initialization_is_atomic_and_can_be_retried(scope, monkeypatch):
    platform, workspace = scope
    store = platform.store
    schema = break_schema(monkeypatch)
    with pytest.raises(sqlite3.OperationalError, match="missing_automation_init_source"):
        automation.AutomationService(store)
    assert objects(store) == []
    assert not store.connection.in_transaction
    assert platform.workspaces.get(workspace.id) == workspace
    monkeypatch.setattr(automation, "SCHEMA", schema)
    automation.AutomationService(store)
    assert len(objects(store)) == 4


def test_caught_initialization_failure_keeps_outer_state_and_transaction(scope, monkeypatch):
    platform, workspace = scope
    store = platform.store
    break_schema(monkeypatch)
    with store.transaction() as db:
        db.execute("UPDATE workspaces SET status='archived' WHERE id=?", (workspace.id,))
        with pytest.raises(sqlite3.OperationalError, match="missing_automation_init_source"):
            automation.AutomationService(store)
        assert store.connection.in_transaction
        assert objects(store) == []
        assert platform.workspaces.get(workspace.id).status == "archived"
        Store.emit(db, "owner.continued", workspace_id=workspace.id)
    assert platform.workspaces.get(workspace.id).status == "archived"
    assert platform.events(workspace.id)[-1]["kind"] == "owner.continued"
    assert not store.connection.in_transaction


def test_prepared_constructor_is_readonly_while_another_writer_is_active(scope):
    platform, workspace = scope
    store = platform.store
    automation.AutomationService(store)
    store.connection.execute("PRAGMA busy_timeout=200")
    statements = []
    with Store(store.home) as writer, writer.transaction() as db:
        db.execute("UPDATE workspaces SET status='archived' WHERE id=?", (workspace.id,))
        store.connection.execute("PRAGMA query_only=ON")
        store.connection.set_trace_callback(statements.append)
        try:
            automation.AutomationService(store)
        finally:
            store.connection.set_trace_callback(None)
            store.connection.execute("PRAGMA query_only=OFF")
        assert writer.connection.in_transaction
    assert len(statements) == 1
    assert statements[0].lstrip().upper().startswith("SELECT")
    assert not store.connection.in_transaction


def test_missing_schema_does_not_bypass_query_only_or_end_outer_transaction(scope):
    platform, _ = scope
    store = platform.store
    with store.transaction(immediate=False):
        store.connection.execute("PRAGMA query_only=ON")
        try:
            with pytest.raises(sqlite3.OperationalError, match="readonly"):
                automation.AutomationService(store)
            assert store.connection.in_transaction
            assert objects(store) == []
        finally:
            store.connection.execute("PRAGMA query_only=OFF")
    assert not store.connection.in_transaction


def test_schema_error_that_aborts_outer_transaction_preserves_original_error(scope):
    platform, workspace = scope
    store = platform.store
    before = platform.events(workspace.id)
    with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), store.transaction() as db:
        Store.emit(db, "initialization.must_rollback", workspace_id=workspace.id)
        with store.schema_transaction() as nested:
            nested.execute("INSERT OR ROLLBACK INTO workspaces SELECT * FROM workspaces")
    assert not store.connection.in_transaction
    assert platform.events(workspace.id) == before


def test_partial_schema_is_completed_without_replacing_existing_jobs(scope):
    platform, workspace = scope
    store = platform.store
    with store.transaction() as db:
        for statement in automation.SCHEMA.split(";")[:2]:
            db.execute(statement)
        db.execute(
            "INSERT INTO automation_jobs(id,workspace_id,callback,trigger_kind,config_json,created_at,updated_at) "
            "VALUES('retained',?,'trusted','manual','{}',1,1)", (workspace.id,))
    assert len(objects(store)) == 2
    service = automation.AutomationService(store)
    assert len(objects(store)) == 4
    assert service.job("retained")["callback"] == "trusted"
    assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 7


def test_concurrent_cold_initialization_uses_independent_connections(scope):
    platform, _ = scope
    home = platform.store.home

    def initialize(_):
        with Store(home) as store:
            automation.AutomationService(store)
            return objects(store)

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(initialize, range(8)))
    assert all(len(result) == 4 for result in results)
    assert all(result == results[0] for result in results)
