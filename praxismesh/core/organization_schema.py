"""Additive organization migrations preserve legacy task ownership without inferred Organizations/Roles."""
from .organization import DIRECTIVE_TARGET_SCHEMA, SCHEMA


def migrate(db, version=3):
    if version < 4:
        for statement in SCHEMA.split(';'):
            if statement.strip():
                db.execute(statement)
    else:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'role_tasks' not in tables:
            raise ValueError('Unreleased old v4 draft database detected; preserve it and use a fresh development data directory rather than guessing migration ownership')
        columns = {row[1] for row in db.execute('PRAGMA table_info(directives)')}
        if 'received_by' not in columns:
            db.execute('ALTER TABLE directives ADD COLUMN received_by TEXT REFERENCES agents(id)')
        db.execute("CREATE TABLE IF NOT EXISTS role_details(role_id TEXT PRIMARY KEY REFERENCES roles(id), responsibilities_json TEXT NOT NULL DEFAULT '[]', authority_json TEXT NOT NULL DEFAULT '[]', scope_json TEXT NOT NULL DEFAULT '[]', interfaces_json TEXT NOT NULL DEFAULT '[]')")
    for statement in DIRECTIVE_TARGET_SCHEMA.split(';'):
        if statement.strip():
            db.execute(statement)
    columns = {row[1] for row in db.execute('PRAGMA table_info(directives)')}
    if 'workspace_id' not in columns:
        # Legacy records retain effective scope; never infer environments from receiver/history/discussion.
        db.execute('ALTER TABLE directives ADD COLUMN workspace_id TEXT REFERENCES workspaces(id)')
    db.execute('PRAGMA user_version=7')
