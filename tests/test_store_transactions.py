"""Schema migration/domain events share explicit transactions; failures leave no partial schema."""
import sqlite3

import pytest

from praxismesh.core import organization_schema
from praxismesh.core.store import _SCHEMA, Store
from praxismesh.workspaces import WorkspaceManager


@pytest.mark.parametrize("version", [0, 1, 2, 3])
def test_migration_failure_rolls_back_entire_upgrade(tmp_path, monkeypatch, version):
    home = tmp_path / "data"
    home.mkdir()
    path = home / "platform.sqlite3"
    with sqlite3.connect(path) as db:
        if version:
            db.executescript(_SCHEMA)
            if version == 1:
                db.execute("DROP TABLE map_baselines")
            if version < 3:
                db.execute("DROP TABLE task_dependencies")
            db.execute("PRAGMA user_version=" + str(version))
            db.execute("INSERT INTO workspaces VALUES('existing', '/retained', 'persistent', 'active', 1, 1, 'deny')")
        before = db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall()

    migrate = organization_schema.migrate

    def interrupted(db, old_version):
        migrate(db, old_version)
        db.execute("UPDATE workspaces SET status='archived'")
        Store.emit(db, "migration.must_rollback", workspace_id="existing")
        raise RuntimeError("migration interrupted")

    monkeypatch.setattr(organization_schema, "migrate", interrupted)
    with pytest.raises(RuntimeError, match="migration interrupted"):
        Store(home)
    with sqlite3.connect(path) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == version
        assert db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY type,name").fetchall() == before
        if version:
            assert db.execute("SELECT status FROM workspaces").fetchone()[0] == "active"
            assert db.execute("SELECT count(*) FROM events").fetchone()[0] == 0

    # Reopen the same directory after repair, without deleting failed databases/guessing migration ownership.
    monkeypatch.setattr(organization_schema, "migrate", migrate)
    with Store(home) as store:
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 7
        if version:
            assert WorkspaceManager(store).get("existing").status == "active"
        else:
            project = tmp_path / "project"
            project.mkdir()
            WorkspaceManager(store).attach(project)


def test_sqlite_automatic_rollback_preserves_original_error(tmp_path):
    with Store(tmp_path / "data") as store:
        project = tmp_path / "project"
        project.mkdir()
        workspace = WorkspaceManager(store).attach(project)
        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE"), store.transaction() as db:
            db.execute("UPDATE workspaces SET status='archived'")
            Store.emit(db, "must_rollback", workspace_id=workspace.id)
            db.execute("INSERT OR ROLLBACK INTO workspaces SELECT * FROM workspaces")
        assert not store.connection.in_transaction
        assert WorkspaceManager(store).get(workspace.id).status == "active"
        assert not any(event["kind"] == "must_rollback" for event in store.events(workspace.id))
        with store.transaction() as db:
            Store.emit(db, "after_rollback", workspace_id=workspace.id)
        assert store.events(workspace.id)[-1]["kind"] == "after_rollback"


def test_failed_commit_rolls_back_state_and_events(tmp_path):
    with Store(tmp_path / "data") as store:
        with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"), store.transaction() as db:
            db.execute("PRAGMA defer_foreign_keys=ON")
            db.execute("INSERT INTO task_dependencies VALUES('missing', 'also_missing', 'not committed')")
            Store.emit(db, "must_rollback", workspace_id="fixture")
        assert not store.connection.in_transaction
        assert store.events("fixture") == []
        assert store.connection.execute("SELECT count(*) FROM task_dependencies").fetchone()[0] == 0
        with store.transaction() as db:
            Store.emit(db, "after_commit_failure", workspace_id="fixture")
        assert store.events("fixture")[0]["kind"] == "after_commit_failure"
