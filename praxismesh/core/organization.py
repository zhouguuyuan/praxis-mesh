"""组织对象及可加性迁移；任务和运行仍复用平台唯一数据库。"""
from dataclasses import dataclass


@dataclass(frozen=True)
class Organization:
    id: str
    name: str
    kind: str
    status: str
    created_at: float


@dataclass(frozen=True)
class Role:
    id: str
    organization_id: str
    name: str
    purpose: str
    requirements: tuple[str, ...]
    capacity: int
    status: str
    generation: int
    responsibilities: tuple[str, ...] = ()
    authority: tuple[str, ...] = ()
    scope: tuple[str, ...] = ()
    interfaces: tuple[str, ...] = ()


@dataclass(frozen=True)
class Appointment:
    id: str
    agent_id: str
    role_id: str
    token: int
    expires_at: float
    status: str


@dataclass(frozen=True)
class Execution:
    id: str
    task_id: str
    agent_id: str
    appointment_id: str
    token: int
    status: str
    checkpoint: dict
    run_id: str | None
    cleanup: str
    created_at: float
    updated_at: float


@dataclass(frozen=True)
class Message:
    id: str
    organization_id: str
    role_id: str | None
    task_id: str | None
    sender: str
    kind: str
    mode: str
    content: str
    slice_id: str | None
    reply_to: str | None
    status: str
    created_at: float
    sender_agent_id: str | None = None
    sender_role_id: str | None = None
    sender_execution_id: str | None = None
    sender_appointment_id: str | None = None


@dataclass(frozen=True)
class Memory:
    id: str
    organization_id: str
    scope: str
    owner_id: str
    content: str
    source: str
    kind: str
    valid: bool
    supersedes: str | None
    created_at: float


def normalize_directive_targets(value):
    """同一原始指令的明确职责子条款；空目标不能隐式变为组织广播。"""
    if not isinstance(value, list) or not 1 <= len(value) <= 200:
        raise ValueError('指令须包含1至200个明确职责目标，空目标不等于全局')
    targets, seen = [], set()
    for target in value:
        if (not isinstance(target, dict) or not {'role_id', 'content'} <= set(target)
                or set(target) - {'role_id', 'task_id', 'content'}):
            raise ValueError('指令目标只能声明role_id、content和可选task_id')
        role_id, task_id = target['role_id'], target.get('task_id')
        for item in (role_id, task_id):
            if item is not None and (not isinstance(item, str) or not item.strip() or len(item) > 200):
                raise ValueError('指令目标身份无效')
        if role_id is None:
            raise ValueError('多职责指令不能用空角色隐式广播')
        body = target['content']
        if not isinstance(body, str) or not body.strip() or len(body) > 64000:
            raise ValueError('指令目标必须包含明确职责内容')
        scope = (role_id, task_id)
        if scope in seen:
            raise ValueError('指令目标职责与任务范围重复')
        seen.add(scope)
        targets.append({'role_id': role_id, 'task_id': task_id, 'content': body})
    return targets


DIRECTIVE_TARGET_SCHEMA = """
CREATE TABLE IF NOT EXISTS directive_targets (
 id TEXT PRIMARY KEY, directive_id TEXT NOT NULL REFERENCES directives(id),
 role_id TEXT NOT NULL REFERENCES roles(id), task_id TEXT REFERENCES tasks(id),
 workspace_id TEXT REFERENCES workspaces(id), content TEXT NOT NULL,
 position INTEGER NOT NULL, UNIQUE(directive_id,position)
);
CREATE INDEX IF NOT EXISTS directive_target_scope ON directive_targets(role_id,task_id,workspace_id);
"""


SCHEMA = """
CREATE TABLE IF NOT EXISTS organizations (
 id TEXT PRIMARY KEY, name TEXT NOT NULL, kind TEXT NOT NULL CHECK(kind IN ('temporary','persistent')),
 status TEXT NOT NULL DEFAULT 'active', created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS organization_workspaces (
 organization_id TEXT NOT NULL REFERENCES organizations(id),
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), PRIMARY KEY(organization_id,workspace_id)
);
CREATE TABLE IF NOT EXISTS roles (
 id TEXT PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations(id),
 name TEXT NOT NULL, purpose TEXT NOT NULL, requirements_json TEXT NOT NULL,
 capacity INTEGER NOT NULL DEFAULT 1 CHECK(capacity>0), status TEXT NOT NULL DEFAULT 'active',
 generation INTEGER NOT NULL DEFAULT 0, UNIQUE(organization_id,name)
);
CREATE TABLE IF NOT EXISTS role_details (
 role_id TEXT PRIMARY KEY REFERENCES roles(id), responsibilities_json TEXT NOT NULL DEFAULT '[]',
 authority_json TEXT NOT NULL DEFAULT '[]', scope_json TEXT NOT NULL DEFAULT '[]', interfaces_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS agents (
 id TEXT PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations(id),
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), runtime TEXT NOT NULL, model TEXT,
 lifecycle TEXT NOT NULL, work_status TEXT NOT NULL, heartbeat_at REAL NOT NULL,
 incarnation INTEGER NOT NULL DEFAULT 1, capabilities_json TEXT NOT NULL DEFAULT '[]'
);
CREATE TABLE IF NOT EXISTS appointments (
 id TEXT PRIMARY KEY, agent_id TEXT NOT NULL REFERENCES agents(id),
 role_id TEXT NOT NULL REFERENCES roles(id), token INTEGER NOT NULL,
 expires_at REAL NOT NULL, status TEXT NOT NULL,
 UNIQUE(role_id,token)
);
CREATE UNIQUE INDEX IF NOT EXISTS agent_one_appointment ON appointments(agent_id) WHERE status='active';
CREATE INDEX IF NOT EXISTS role_appointments ON appointments(role_id,status,expires_at);
CREATE TABLE IF NOT EXISTS role_tasks (
 task_id TEXT PRIMARY KEY REFERENCES tasks(id), role_id TEXT NOT NULL REFERENCES roles(id),
 priority INTEGER NOT NULL DEFAULT 0, human INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS executions (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 agent_id TEXT NOT NULL REFERENCES agents(id), appointment_id TEXT NOT NULL REFERENCES appointments(id),
 token INTEGER NOT NULL, status TEXT NOT NULL, checkpoint_json TEXT NOT NULL DEFAULT '{}',
 run_id TEXT UNIQUE REFERENCES runs(id), cleanup TEXT NOT NULL DEFAULT 'not_started',
 created_at REAL NOT NULL, updated_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS task_one_execution ON executions(task_id) WHERE status='running';
CREATE UNIQUE INDEX IF NOT EXISTS agent_one_execution ON executions(agent_id) WHERE status='running';
CREATE TABLE IF NOT EXISTS organization_messages (
 id TEXT PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations(id),
 role_id TEXT REFERENCES roles(id), task_id TEXT REFERENCES tasks(id), sender TEXT NOT NULL,
 kind TEXT NOT NULL, mode TEXT NOT NULL, content TEXT NOT NULL, slice_id TEXT,
 reply_to TEXT REFERENCES organization_messages(id), status TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS role_inbox ON organization_messages(role_id,status,created_at);
CREATE TABLE IF NOT EXISTS directives (
 id TEXT PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations(id),
 request_id TEXT NOT NULL, source TEXT NOT NULL, content TEXT NOT NULL,
 intent TEXT NOT NULL, role_id TEXT REFERENCES roles(id), task_id TEXT REFERENCES tasks(id),
 status TEXT NOT NULL, supersedes TEXT REFERENCES directives(id), created_at REAL NOT NULL,
 received_by TEXT REFERENCES agents(id), workspace_id TEXT REFERENCES workspaces(id),
 UNIQUE(organization_id,source,request_id)
);
CREATE TABLE IF NOT EXISTS directive_records (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, directive_id TEXT NOT NULL REFERENCES directives(id),
 action TEXT NOT NULL, detail_json TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS organization_memories (
 id TEXT PRIMARY KEY, organization_id TEXT NOT NULL REFERENCES organizations(id),
 scope TEXT NOT NULL, owner_id TEXT NOT NULL, content TEXT NOT NULL, source TEXT NOT NULL,
 kind TEXT NOT NULL, valid INTEGER NOT NULL DEFAULT 1,
 supersedes TEXT REFERENCES organization_memories(id), created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS organization_memory_scope ON organization_memories(organization_id,scope,owner_id,valid);
CREATE VIRTUAL TABLE IF NOT EXISTS organization_memory_fts USING fts5(memory_id UNINDEXED,content);
CREATE TABLE IF NOT EXISTS execution_effects (
 id TEXT PRIMARY KEY, task_id TEXT NOT NULL REFERENCES tasks(id),
 execution_id TEXT NOT NULL REFERENCES executions(id), operation_key TEXT NOT NULL,
 description TEXT NOT NULL, status TEXT NOT NULL, evidence_json TEXT NOT NULL DEFAULT '{}',
 UNIQUE(task_id,operation_key)
);
CREATE TABLE IF NOT EXISTS resource_writes (
 workspace_id TEXT NOT NULL REFERENCES workspaces(id), resource TEXT NOT NULL,
 version INTEGER NOT NULL, content TEXT NOT NULL, execution_id TEXT NOT NULL REFERENCES executions(id),
 PRIMARY KEY(workspace_id,resource)
);
CREATE TABLE IF NOT EXISTS internal_executors (
 id TEXT PRIMARY KEY, execution_id TEXT NOT NULL REFERENCES executions(id),
 native_id TEXT NOT NULL, kind TEXT NOT NULL, status TEXT NOT NULL,
 result_json TEXT NOT NULL DEFAULT '{}', UNIQUE(execution_id,native_id)
);
""" + DIRECTIVE_TARGET_SCHEMA
