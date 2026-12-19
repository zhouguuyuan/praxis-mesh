"""可加性组织迁移：旧任务保持原归属，不推断组织与角色。"""
from .organization import DIRECTIVE_TARGET_SCHEMA, SCHEMA


PROTOCOL_SCHEMA = """
CREATE TABLE IF NOT EXISTS protocol_commands (
 id TEXT PRIMARY KEY,
 command TEXT NOT NULL,
 idempotency_key TEXT NOT NULL UNIQUE,
 actor TEXT NOT NULL,
 authority TEXT NOT NULL,
 correlation_id TEXT,
 causation_id TEXT,
 expected_version INTEGER,
 payload_json TEXT NOT NULL,
 status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','applied','failed')),
 result_json TEXT,
 error_json TEXT,
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_grants (
 id TEXT PRIMARY KEY,
 task_id TEXT NOT NULL REFERENCES tasks(id),
 workspace_id TEXT NOT NULL REFERENCES workspaces(id),
 runtime TEXT NOT NULL,
 access TEXT NOT NULL CHECK(access IN ('read-only','read-write')),
 actor TEXT NOT NULL,
 authority TEXT NOT NULL,
 fencing_token TEXT NOT NULL,
 execution_id TEXT REFERENCES executions(id),
 session_id TEXT,
 capabilities_json TEXT NOT NULL,
 budget_usd REAL,
 issued_at REAL NOT NULL,
 expires_at REAL
);
CREATE INDEX IF NOT EXISTS execution_grants_task ON execution_grants(task_id, issued_at);
CREATE TABLE IF NOT EXISTS run_attempts (
 id TEXT PRIMARY KEY,
 task_id TEXT NOT NULL REFERENCES tasks(id),
 grant_id TEXT NOT NULL REFERENCES execution_grants(id),
 run_id TEXT REFERENCES runs(id),
 runtime TEXT NOT NULL,
 status TEXT NOT NULL,
 unknown_reason TEXT,
 created_at REAL NOT NULL,
 updated_at REAL NOT NULL,
 command_id TEXT REFERENCES protocol_commands(id),
 execution_id TEXT REFERENCES executions(id),
 resumed_from_attempt_id TEXT REFERENCES run_attempts(id)
);

CREATE INDEX IF NOT EXISTS run_attempts_task ON run_attempts(task_id, created_at);
CREATE TABLE IF NOT EXISTS protocol_observations (
 id TEXT PRIMARY KEY,
 attempt_id TEXT NOT NULL REFERENCES run_attempts(id),
 kind TEXT NOT NULL,
 evidence_class TEXT NOT NULL CHECK(evidence_class IN ('observed','declared','unknown')),
 cursor INTEGER NOT NULL,
 payload_json TEXT NOT NULL,
 created_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS protocol_receipts (
 id TEXT PRIMARY KEY,
 attempt_id TEXT NOT NULL UNIQUE REFERENCES run_attempts(id),
 status TEXT NOT NULL,
 native_exit_code INTEGER,
 session_id TEXT,
 authority TEXT NOT NULL,
 payload_json TEXT NOT NULL,
 created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS protocol_attestations (
 id TEXT PRIMARY KEY,
 task_id TEXT NOT NULL REFERENCES tasks(id),
 actor TEXT NOT NULL,
 authority TEXT NOT NULL,
 evidence_json TEXT NOT NULL,
 created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS protocol_attestations_task ON protocol_attestations(task_id, created_at);
"""


_ATTEMPT_BINDING_TRIGGERS = (
    """
    CREATE TRIGGER IF NOT EXISTS run_attempt_task_match_insert
    BEFORE INSERT ON run_attempts
    WHEN NEW.run_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM runs WHERE id=NEW.run_id AND task_id=NEW.task_id
    )
    BEGIN SELECT RAISE(ABORT, 'run_attempt task does not match run'); END
    """,
    """
    CREATE TRIGGER IF NOT EXISTS run_attempt_task_match_update
    BEFORE UPDATE OF run_id, task_id ON run_attempts
    WHEN NEW.run_id IS NOT NULL AND NOT EXISTS (
        SELECT 1 FROM runs WHERE id=NEW.run_id AND task_id=NEW.task_id
    )
    BEGIN SELECT RAISE(ABORT, 'run_attempt task does not match run'); END
    """,
)


def _has_global_fencing_unique(db):
    """检测早期 v8 草稿对 Appointment token 的错误全局唯一约束。"""
    for row in db.execute("PRAGMA index_list(execution_grants)"):
        if not row[2]:
            continue
        columns = [item[2] for item in db.execute(f"PRAGMA index_info({row[1]!r})")]
        if columns == ["fencing_token"]:
            return True
    return False


def needs_protocol_upgrade(db):
    """早期 v8 草稿可能已有全部字段，但缺少绑定约束或仍有全局 token 唯一约束。"""
    attempts = {row[1] for row in db.execute('PRAGMA table_info(run_attempts)')}
    grants = {row[1] for row in db.execute('PRAGMA table_info(execution_grants)')}
    required = {'attempt_by_command_id', 'attempt_by_grant_id', 'attempt_by_run_id', 'observation_position',
                'run_attempt_task_match_insert', 'run_attempt_task_match_update'}
    bindings = {row[0] for row in db.execute(
        "SELECT name FROM sqlite_master WHERE tbl_name IN ('run_attempts','protocol_observations')")}
    return (not {'command_id', 'execution_id', 'resumed_from_attempt_id'} <= attempts
            or 'execution_id' not in grants or not required <= bindings or _has_global_fencing_unique(db))


def _rebuild_protocol_tables_without_global_fence_unique(db):
    """保留协议事实，移除 SQLite 无法直接 DROP 的内联 UNIQUE 约束。"""
    if not _has_global_fencing_unique(db):
        return
    for name in (
        "attempt_by_command_id", "attempt_by_grant_id", "attempt_by_run_id",
        "observation_position", "execution_grants_task", "protocol_attestations_task",
    ):
        db.execute(f"DROP INDEX IF EXISTS {name}")
    # 先移除依赖者，再移除被引用表；SQLite 会同步更新旧表的 FK 定义。
    for name in ("protocol_receipts", "protocol_observations", "run_attempts", "execution_grants"):
        db.execute(f"ALTER TABLE {name} RENAME TO {name}_legacy_fence")
    for statement in PROTOCOL_SCHEMA.split(';'):
        if statement.strip():
            db.execute(statement)

    grant_columns = {row[1] for row in db.execute("PRAGMA table_info(execution_grants_legacy_fence)")}
    db.execute(
        "INSERT INTO execution_grants "
        "(id,task_id,workspace_id,runtime,access,actor,authority,fencing_token,execution_id,session_id,"
        "capabilities_json,budget_usd,issued_at,expires_at) "
        "SELECT id,task_id,workspace_id,runtime,access,actor,authority,fencing_token,"
        f"{'execution_id' if 'execution_id' in grant_columns else 'NULL'},session_id,"
        "capabilities_json,budget_usd,issued_at,expires_at FROM execution_grants_legacy_fence"
    )
    attempt_columns = {row[1] for row in db.execute("PRAGMA table_info(run_attempts_legacy_fence)")}
    db.execute(
        "INSERT INTO run_attempts "
        "(id,task_id,grant_id,run_id,runtime,status,unknown_reason,created_at,updated_at,command_id,execution_id,resumed_from_attempt_id) "
        "SELECT id,task_id,grant_id,run_id,runtime,status,unknown_reason,created_at,updated_at,"
        f"{'command_id' if 'command_id' in attempt_columns else 'NULL'},"
        f"{'execution_id' if 'execution_id' in attempt_columns else 'NULL'},"
        f"{'resumed_from_attempt_id' if 'resumed_from_attempt_id' in attempt_columns else 'NULL'} "
        "FROM run_attempts_legacy_fence"
    )
    db.execute(
        "INSERT INTO protocol_observations "
        "(id,attempt_id,kind,evidence_class,cursor,payload_json,created_at) "
        "SELECT id,attempt_id,kind,evidence_class,cursor,payload_json,created_at "
        "FROM protocol_observations_legacy_fence"
    )
    db.execute(
        "INSERT INTO protocol_receipts "
        "(id,attempt_id,status,native_exit_code,session_id,authority,payload_json,created_at) "
        "SELECT id,attempt_id,status,native_exit_code,session_id,authority,payload_json,created_at "
        "FROM protocol_receipts_legacy_fence"
    )
    for name in ("protocol_receipts", "protocol_observations", "run_attempts", "execution_grants"):
        db.execute(f"DROP TABLE {name}_legacy_fence")


def migrate(db, version=3):
    if version < 4:
        for statement in SCHEMA.split(';'):
            if statement.strip():
                db.execute(statement)
    else:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'role_tasks' not in tables:
            raise ValueError('检测到未发布的旧 v4 草稿数据库；请保留它并使用新的开发数据目录，不能猜测迁移归属')
        columns = {row[1] for row in db.execute('PRAGMA table_info(directives)')}
        if 'received_by' not in columns:
            db.execute('ALTER TABLE directives ADD COLUMN received_by TEXT REFERENCES agents(id)')
        db.execute("CREATE TABLE IF NOT EXISTS role_details(role_id TEXT PRIMARY KEY REFERENCES roles(id), responsibilities_json TEXT NOT NULL DEFAULT '[]', authority_json TEXT NOT NULL DEFAULT '[]', scope_json TEXT NOT NULL DEFAULT '[]', interfaces_json TEXT NOT NULL DEFAULT '[]')")
    for statement in DIRECTIVE_TARGET_SCHEMA.split(';'):
        if statement.strip():
            db.execute(statement)
    columns = {row[1] for row in db.execute('PRAGMA table_info(directives)')}
    if 'workspace_id' not in columns:
        # 旧记录保留原有效范围，不从接收者或历史讨论猜测工作环境。
        db.execute('ALTER TABLE directives ADD COLUMN workspace_id TEXT REFERENCES workspaces(id)')
    if version < 8:
        for statement in PROTOCOL_SCHEMA.split(';'):
            if statement.strip():
                db.execute(statement)
    _rebuild_protocol_tables_without_global_fence_unique(db)
    for statement in _ATTEMPT_BINDING_TRIGGERS:
        db.execute(statement)
    # 草稿库没有命令关联；保留历史空值，不猜测归属。重复派工记录会使升级原子失败。
    grant_columns = {row[1] for row in db.execute('PRAGMA table_info(execution_grants)')}
    if 'execution_id' not in grant_columns:
        db.execute('ALTER TABLE execution_grants ADD COLUMN execution_id TEXT REFERENCES executions(id)')
    attempt_columns = {row[1] for row in db.execute('PRAGMA table_info(run_attempts)')}
    if 'command_id' not in attempt_columns:
        db.execute('ALTER TABLE run_attempts ADD COLUMN command_id TEXT REFERENCES protocol_commands(id)')
    if 'execution_id' not in attempt_columns:
        db.execute('ALTER TABLE run_attempts ADD COLUMN execution_id TEXT REFERENCES executions(id)')
    if 'resumed_from_attempt_id' not in attempt_columns:
        db.execute('ALTER TABLE run_attempts ADD COLUMN resumed_from_attempt_id TEXT REFERENCES run_attempts(id)')
    db.execute('DROP INDEX IF EXISTS one_attempt_per_command')
    db.execute('DROP INDEX IF EXISTS protocol_observations_cursor')
    for column in ('command_id', 'grant_id', 'run_id'):
        db.execute(f'CREATE UNIQUE INDEX IF NOT EXISTS attempt_by_{column} ON run_attempts({column})')
    db.execute('CREATE UNIQUE INDEX IF NOT EXISTS observation_position ON protocol_observations(attempt_id,cursor)')
    db.execute('PRAGMA user_version=8')
