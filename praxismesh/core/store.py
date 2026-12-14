"""SQLite exclusively owns state/events; domain updates and events commit in one transaction."""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4


def new_id(prefix: str) -> str:
    return prefix + "_" + uuid4().hex


def encode(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def data_home(path: str | Path | None = None) -> Path:
    if path is not None:
        return Path(path).expanduser().resolve()
    configured = os.environ.get("PRAXISMESH_DATA_HOME")
    if configured:
        return Path(configured).expanduser().resolve()
    return (Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local/share")) / "praxismesh").resolve()


_SCHEMA = """
CREATE TABLE IF NOT EXISTS workspaces (
 id TEXT PRIMARY KEY, root TEXT NOT NULL UNIQUE, kind TEXT NOT NULL,
 status TEXT NOT NULL, created_at REAL NOT NULL, touched_at REAL NOT NULL,
 external_policy TEXT NOT NULL DEFAULT 'deny'
);
CREATE TABLE IF NOT EXISTS tasks (
 id TEXT PRIMARY KEY, workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 slice_id TEXT NOT NULL, goal TEXT NOT NULL, context TEXT NOT NULL,
 constraints_json TEXT NOT NULL, acceptance_json TEXT NOT NULL, status TEXT NOT NULL,
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id), runtime TEXT NOT NULL,
 status TEXT NOT NULL, session_id TEXT, process_exit_code INTEGER,
 result_json TEXT NOT NULL DEFAULT '{}', created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_active_run ON runs(task_id)
 WHERE status IN ('pending','running');
CREATE TABLE IF NOT EXISTS events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, kind TEXT NOT NULL, workspace_id TEXT,
 task_id TEXT, run_id TEXT, payload_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS events_scope ON events(workspace_id,task_id,seq);
CREATE TABLE IF NOT EXISTS contexts (
 id TEXT PRIMARY KEY, scope TEXT NOT NULL, owner_id TEXT NOT NULL,
 content TEXT NOT NULL, source TEXT NOT NULL, kind TEXT NOT NULL,
 valid INTEGER NOT NULL DEFAULT 1, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS contexts_scope ON contexts(scope,owner_id,valid);
CREATE VIRTUAL TABLE IF NOT EXISTS context_fts USING fts5(context_id UNINDEXED, content);
CREATE TABLE IF NOT EXISTS project_maps (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id), payload_json TEXT NOT NULL,
 updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS map_baselines (
 workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id), payload_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS task_dependencies (
 task_id TEXT NOT NULL REFERENCES tasks(id), source_task_id TEXT NOT NULL REFERENCES tasks(id),
 summary TEXT NOT NULL, PRIMARY KEY(task_id,source_task_id), CHECK(task_id != source_task_id)
);
PRAGMA user_version=3;
"""


class Store:
    def __init__(self, home: str | Path | None = None):
        self.home = data_home(home)
        self.home.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.path = self.home / "platform.sqlite3"
        if self.path.is_symlink():
            raise ValueError("Platform database must not be a symbolic link")
        # Restrict new-file permissions before opening SQLite without changing the caller’s umask.
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600)
        os.close(fd)
        self.connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        # Only the initializer performs WAL switching/DDL; concurrent entry points must not compete for journal locks.
        lock_fd = os.open(self.home / "initialize.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6, 7):
                raise ValueError(f"Unsupported database version {version}; use a matching version. Automatic downgrade is forbidden")
            mode = self.connection.execute("PRAGMA journal_mode").fetchone()[0]
            if mode.lower() != "wal":
                self.connection.execute("PRAGMA journal_mode=WAL")
            if version < 7:
                from .organization_schema import migrate
                # Initial creation, historical upgrades and organization migration share one commit. executescript implicitly commits,
                # so execute controlled DDL individually, avoiding intermediate versions on failure.
                with self.transaction() as db:
                    if version == 0:
                        for statement in _SCHEMA.split(';'):
                            if statement.strip():
                                db.execute(statement)
                    elif version < 3:
                        if version == 1:
                            db.execute("CREATE TABLE IF NOT EXISTS map_baselines(workspace_id TEXT PRIMARY KEY REFERENCES workspaces(id), payload_json TEXT NOT NULL)")
                        db.execute("CREATE TABLE IF NOT EXISTS task_dependencies(task_id TEXT NOT NULL REFERENCES tasks(id), source_task_id TEXT NOT NULL REFERENCES tasks(id), summary TEXT NOT NULL, PRIMARY KEY(task_id,source_task_id), CHECK(task_id != source_task_id))")
                    migrate(db, version)
        except BaseException:
            self.close()
            raise
        finally:
            os.close(lock_fd)

    def close(self):
        self.connection.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    @contextmanager
    def transaction(self, *, immediate=True):
        """Write paths acquire locks by default; multiquery snapshots may explicitly choose deferred transactions."""
        self.connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield self.connection
            self.connection.execute("COMMIT")
        except BaseException:
            # SQLite conflict handling/errors may already roll back; cleanup errors must not hide original failures.
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    @contextmanager
    def schema_transaction(self):
        """Extension initialization commits independently or uses savepoints without owning the caller’s transaction commit."""
        if not self.connection.in_transaction:
            with self.transaction() as db:
                yield db
            return
        name = new_id("schema")
        self.connection.execute(f"SAVEPOINT {name}")
        try:
            yield self.connection
            self.connection.execute(f"RELEASE SAVEPOINT {name}")
        except BaseException:
            # Native errors may already remove the entire transaction/savepoint; never hide the original failure.
            if self.connection.in_transaction:
                self.connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
                self.connection.execute(f"RELEASE SAVEPOINT {name}")
            raise

    @staticmethod
    def emit(db, kind: str, *, workspace_id=None, task_id=None, run_id=None, payload=None):
        db.execute(
            "INSERT INTO events(kind,workspace_id,task_id,run_id,payload_json,created_at) VALUES(?,?,?,?,?,?)",
            (kind, workspace_id, task_id, run_id, encode(payload or {}), time.time()),
        )

    def events(self, workspace_id: str, *, task_id: str | None = None, after: int = 0, limit: int = 100):
        if not 1 <= limit <= 1000 or after < 0:
            raise ValueError("Event pagination requires after>=0、1<=limit<=1000")
        if task_id is None:
            # Workspace views return public events only; private task events require an explicit task.
            rows = self.connection.execute(
                "SELECT * FROM events WHERE workspace_id=? AND task_id IS NULL AND seq>? ORDER BY seq LIMIT ?",
                (workspace_id, after, limit),
            )
        else:
            rows = self.connection.execute(
                "SELECT * FROM events WHERE workspace_id=? AND task_id=? AND seq>? ORDER BY seq LIMIT ?",
                (workspace_id, task_id, after, limit),
            )
        return [{**dict(row), "payload": json.loads(row["payload_json"])} for row in rows]
