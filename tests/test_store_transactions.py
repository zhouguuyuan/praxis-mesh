"""数据库迁移与领域事件共用显式事务，失败不能留下半成品。"""
import os
import sqlite3
import subprocess
import sys

import pytest

from praxismesh.core import organization_schema
from praxismesh.core.store import _SCHEMA, Store
from praxismesh.workspaces import WorkspaceManager


def test_second_host_preserves_live_wal_locks_when_cli_exits(tmp_path):
    home = tmp_path / 'data'
    with Store(home) as first:
        with Store(home):
            pass
        subprocess.run([sys.executable, '-c', 'import sqlite3,sys; db=sqlite3.connect(sys.argv[1]); '
                        'db.execute("PRAGMA user_version").fetchone(); db.close()', str(first.path)], check=True)
        with first.transaction() as db:
            first.emit(db, 'still.open')
        with Store(home) as reader:
            assert reader.connection.execute("SELECT count(*) FROM events WHERE kind='still.open'").fetchone()[0] == 1


@pytest.mark.parametrize('wide', ['directory', 'database'])
def test_permissions_rejected_without_chmod(tmp_path, wide):
    home = tmp_path / 'state'
    home.mkdir(mode=0o700)
    db = home / 'platform.sqlite3'
    db.touch(mode=0o600)
    target = home if wide == 'directory' else db
    target.chmod(0o750 if wide == 'directory' else 0o640)
    original_mode = target.stat().st_mode
    with pytest.raises(PermissionError):
        Store(home)
    assert target.stat().st_mode == original_mode and db.stat().st_size == 0


@pytest.mark.parametrize("version", range(8))
def test_migration_failure_rolls_back_entire_upgrade(tmp_path, monkeypatch, version):
    home = tmp_path / "data"
    home.mkdir(mode=0o700)
    path = home / "platform.sqlite3"
    fd = os.open(path, os.O_CREAT | os.O_RDWR, 0o600)
    os.close(fd)
    path.chmod(0o600)
    with sqlite3.connect(path) as db:
        if version:
            db.executescript(_SCHEMA)
            if version == 1:
                db.execute("DROP TABLE map_baselines")
            if version < 3:
                db.execute("DROP TABLE task_dependencies")
            if version >= 4:
                db.executescript(organization_schema.SCHEMA)
                if version == 4:
                    db.execute('ALTER TABLE directives DROP COLUMN received_by')
                    db.execute('DROP TABLE role_details')
                if version < 7:
                    db.execute('ALTER TABLE directives DROP COLUMN workspace_id')
                if version >= 6:
                    db.executescript(organization_schema.DIRECTIVE_TARGET_SCHEMA)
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

    # 修复后可直接重开同一个目录，无需删除失败数据库或猜测迁移归属。
    monkeypatch.setattr(organization_schema, "migrate", migrate)
    with Store(home) as store:
        assert store.connection.execute("PRAGMA user_version").fetchone()[0] == 8
        if version:
            assert WorkspaceManager(store).get("existing").status == "active"
        else:
            project = tmp_path / "project"
            project.mkdir()
            WorkspaceManager(store).attach(project)


def test_v8_draft_database_adds_missing_protocol_columns(tmp_path):
    home = tmp_path / "draft"
    with Store(home) as store:
        with store.transaction() as db:
            db.execute("DROP INDEX attempt_by_command_id")
            db.execute("CREATE UNIQUE INDEX legacy_fencing_unique ON execution_grants(fencing_token)")
            db.execute("ALTER TABLE run_attempts DROP COLUMN command_id")
            db.execute("ALTER TABLE run_attempts DROP COLUMN execution_id")
            db.execute("ALTER TABLE execution_grants DROP COLUMN execution_id")
            db.execute("PRAGMA user_version=8")

    with Store(home) as upgraded:
        attempts = {row[1] for row in upgraded.connection.execute("PRAGMA table_info(run_attempts)")}
        grants = {row[1] for row in upgraded.connection.execute("PRAGMA table_info(execution_grants)")}
        assert {"command_id", "execution_id", "resumed_from_attempt_id"} <= attempts
        assert "execution_id" in grants
        assert upgraded.connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type='index' AND name='attempt_by_command_id'"
        ).fetchone()
        fencing_indexes = upgraded.connection.execute(
            "PRAGMA index_list(execution_grants)"
        ).fetchall()
        assert not any(row[2] and [item[2] for item in upgraded.connection.execute(
            f"PRAGMA index_info({row[1]!r})"
        )] == ["fencing_token"] for row in fencing_indexes)


def test_v8_complete_columns_still_require_protocol_bindings(tmp_path):
    home = tmp_path / 'draft'
    with Store(home) as store, store.transaction() as db:
        db.execute('DROP TRIGGER run_attempt_task_match_update')
        db.execute('DROP INDEX attempt_by_run_id')
    with Store(home) as store:
        names = {row[0] for row in store.connection.execute("SELECT name FROM sqlite_master WHERE tbl_name='run_attempts'")}
        assert {'run_attempt_task_match_update', 'attempt_by_run_id'} <= names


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
