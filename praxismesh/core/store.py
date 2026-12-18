"""SQLite 是状态和事件的唯一真源；领域更新与事件在同一事务提交。"""
from __future__ import annotations

import fcntl
import json
import os
import sqlite3
import stat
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
        if stat.S_IMODE(self.home.stat().st_mode) & 0o077:
            raise PermissionError("PraxisMesh 数据目录必须是私有目录（仅所有者可访问）；不会自动 chmod 用户数据")
        self.path = self.home / "platform.sqlite3"
        if self.path.is_symlink():
            raise ValueError("平台数据库不能是符号链接")
        # 在 SQLite 打开前限制新文件权限；不改变调用方 umask。
        fd = os.open(self.path, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        os.close(fd)
        if stat.S_IMODE(self.path.stat().st_mode) & 0o077:
            raise PermissionError("PraxisMesh 数据库必须是私有文件（仅所有者可访问）；不会自动 chmod 用户数据")
        self.connection = sqlite3.connect(self.path, timeout=10, isolation_level=None)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        # WAL 切换与 DDL 只由初始化者执行；并发入口不能各自在新连接抢 journal 锁。
        lock_fd = os.open(self.home / "initialize.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        try:
            fcntl.flock(lock_fd, fcntl.LOCK_EX)
            version = self.connection.execute("PRAGMA user_version").fetchone()[0]
            if version not in (0, 1, 2, 3, 4, 5, 6, 7, 8):
                raise ValueError(f"不支持数据库版本 {version}；请使用匹配版本，不能自动降级")
            mode = self.connection.execute("PRAGMA journal_mode").fetchone()[0]
            if mode.lower() != "wal":
                self.connection.execute("PRAGMA journal_mode=WAL")
            attempt_columns = {row[1] for row in self.connection.execute("PRAGMA table_info(run_attempts)")}
            grant_columns = {row[1] for row in self.connection.execute("PRAGMA table_info(execution_grants)")}
            needs_protocol_upgrade = (version < 8 or
                                      not {"command_id", "execution_id", "resumed_from_attempt_id"}.issubset(attempt_columns) or
                                      "execution_id" not in grant_columns)
            if needs_protocol_upgrade:
                from .organization_schema import migrate
                # 初建、历史升级与组织迁移是同一次提交；executescript 会隐式提交，
                # 因此与组织迁移一样逐条执行受控 DDL，不在失败时留下中间版本。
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
        """写路径默认先取得写锁；多查询快照可显式选择 deferred 事务。"""
        self.connection.execute("BEGIN IMMEDIATE" if immediate else "BEGIN")
        try:
            yield self.connection
            self.connection.execute("COMMIT")
        except BaseException:
            # SQLite 的冲突策略或错误可能已回滚；不能用清理错误掩盖原始失败。
            if self.connection.in_transaction:
                self.connection.execute("ROLLBACK")
            raise

    @contextmanager
    def atomic(self):
        """扩展初始化独立提交或使用 savepoint；不取得调用方事务的提交权。"""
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
            # 原生错误可能已经撤销整个事务与 savepoint，不能掩盖原始失败。
            if self.connection.in_transaction:
                self.connection.execute(f"ROLLBACK TO SAVEPOINT {name}")
                self.connection.execute(f"RELEASE SAVEPOINT {name}")
            raise

    schema_transaction = atomic

    @staticmethod
    def emit(db, kind: str, *, workspace_id=None, task_id=None, run_id=None, payload=None):
        db.execute(
            "INSERT INTO events(kind,workspace_id,task_id,run_id,payload_json,created_at) VALUES(?,?,?,?,?,?)",
            (kind, workspace_id, task_id, run_id, encode(payload or {}), time.time()),
        )

    def events(self, workspace_id: str, *, task_id: str | None = None, after: int = 0, limit: int = 100):
        if not 1 <= limit <= 1000 or after < 0:
            raise ValueError("事件分页须为 after>=0、1<=limit<=1000")
        if task_id is None:
            # 工作空间视图只返回公共事件；任务私有事件必须指定任务。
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
