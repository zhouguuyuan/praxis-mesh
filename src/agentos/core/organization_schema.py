"""可加性组织迁移：旧任务保持原归属，不推断组织与角色。"""
from .organization import DIRECTIVE_TARGET_SCHEMA, SCHEMA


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
    db.execute('PRAGMA user_version=7')
