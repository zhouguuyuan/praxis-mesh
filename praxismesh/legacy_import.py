"""将显式选择的旧项目 JSON 转入新核心；不导入旧框架、恢复会话或执行任务。"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path

from .core.store import Store, encode, new_id
from .tasks import text, texts

MAX_RECORD_BYTES = 16 * 1024 * 1024
_AUTHORITY = {'fencing_token', 'lease_id', 'lease_owner', 'session_id', 'token', 'pid', 'process_id'}


def _json(path):
    if path.stat().st_size > MAX_RECORD_BYTES:
        raise ValueError(f'旧记录超过读取预算：{path.name}')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('旧记录必须是 JSON object')
    return value


def _history(value):
    if isinstance(value, dict):
        return {key: _history(item) for key, item in value.items() if key not in _AUTHORITY}
    if isinstance(value, list):
        return [_history(item) for item in value]
    return value


def _acceptance(value, label):
    """保留旧结构化验收的 ID 与正文；不猜测未知字段的含义。"""
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f'{label}必须是非空验收数组')
    result, ids = [], set()
    for criterion in value:
        if isinstance(criterion, str):
            result.append(text(criterion, label))
        elif isinstance(criterion, dict) and set(criterion) == {'id', 'statement'}:
            identity = text(criterion['id'], f'{label} ID')
            statement = text(criterion['statement'], f'{label}正文')
            if identity in ids:
                raise ValueError(f'{label} ID 重复')
            ids.add(identity)
            result.append(f'{identity}: {statement}')
        else:
            raise ValueError(f'{label}含不支持的验收结构')
    return tuple(result)


def _role(record):
    owner = record.get('owner')
    role = owner.get('role') if isinstance(owner, dict) else None
    return text(role, '旧职责') if isinstance(role, str) and role.strip() else '待确认职责'


def _state(record):
    status = text(record.get('status'), '旧状态')
    if status == 'DONE':
        return 'awaiting_acceptance'
    if status in {'CANCELLED', 'FAILED'}:
        return status.lower()
    if status in {'OPEN', 'READY', 'PROPOSED'} and not record.get('execution'):
        return 'ready'
    return 'blocked'


def read_project(registration, *, project_root=None):
    """只读、完整验证已知 Mission/Task；禁用登记不启用、不猜测丢失的验收条件。"""
    source = Path(registration).expanduser().resolve(strict=True)
    record = _json(source)
    if record.get('schema') != 'agentos.project/1' or type(record.get('enabled')) is not bool:
        raise ValueError('不是受支持的旧项目登记')
    name = text(record.get('name'), '旧项目名称')
    if not record['enabled']:
        return {'source': str(source), 'registration': record, 'nodes': [], 'missions': [], 'enabled': False}
    root = Path(project_root or record['project_root']).expanduser().resolve(strict=True)
    state = Path(record['state_root']).expanduser().resolve(strict=True)
    if not root.is_dir() or not state.is_dir():
        raise ValueError('项目根与旧状态根必须是已存在目录')
    missions, nodes, identities = [], [], set()
    for path in sorted((state / 'missions').glob('*.json')):
        mission = _json(path)
        if mission.get('schema') != 'agentos.mission/1':
            raise ValueError(f'不支持的 Mission schema：{path.name}')
        mission_id = text(mission.get('mission_id'), 'Mission ID')
        acceptance = _acceptance(mission.get('acceptance'), 'Mission 验收')
        constraints = texts(mission.get('constraints', []), 'Mission 约束')
        children = mission.get('tasks', [])
        if not isinstance(children, list):
            raise ValueError('Mission.tasks 必须是数组')
        missions.append(mission)
        records = [(None, mission), *[(child.get('task_id'), child) for child in children if isinstance(child, dict)]]
        if len(records) != len(children) + 1:
            raise ValueError('旧 Task 必须是 object')
        child_ids = {text(child.get('task_id'), 'Task ID') for child in children}
        if len(child_ids) != len(children):
            raise ValueError('同一 Mission 不能有重复 Task ID')
        for task_id, item in records:
            if task_id is not None:
                task_id = text(task_id, 'Task ID')
            identity = (mission_id, task_id)
            if identity in identities:
                raise ValueError('重复的 Mission/Task 身份')
            identities.add(identity)
            own_acceptance = item.get('acceptance') or acceptance
            own_constraints = tuple(dict.fromkeys((*constraints, *texts(item.get('constraints', []), 'Task 约束'))))
            dependencies = texts(item.get('depends_on', []), '旧依赖') if task_id is not None else tuple(sorted(child_ids))
            if any(dep not in child_ids or dep == task_id for dep in dependencies):
                raise ValueError('旧依赖缺失或指向自身；不丢弃依赖继续导入')
            nodes.append({'key': identity, 'goal': text(item.get('goal'), '旧任务目标'),
                          'role': _role(item), 'acceptance': _acceptance(own_acceptance, '旧任务验收'),
                          'constraints': own_constraints, 'dependencies': dependencies,
                          'status': _state(item), 'record': _history(item)})
    # 导入前拒绝有环依赖，不把永不就绪的任务伪装为可接管队列。
    graph = {node['key']: [(node['key'][0], dep) for dep in node['dependencies']] for node in nodes}
    visiting, visited = set(), set()
    def visit(identity):
        if identity in visiting:
            raise ValueError('旧任务依赖存在环')
        if identity in visited:
            return
        visiting.add(identity)
        for dependency in graph[identity]:
            visit(dependency)
        visiting.remove(identity)
        visited.add(identity)
    for identity in graph:
        visit(identity)
    return {'source': str(source), 'registration': record, 'name': name, 'project_root': str(root),
            'enabled': True, 'missions': missions, 'nodes': nodes}


def import_project(platform, registration, *, project_root=None):
    """每项目原子写入同一真源；重复导入只复用映射，来源变化拒绝覆盖新进度。"""
    plan = read_project(registration, project_root=project_root)
    if not plan['enabled']:
        return {'status': 'disabled_preserved', 'source': plan['source'], 'tasks': 0}
    store = platform.store
    prior = store.connection.execute(
        "SELECT payload_json FROM events WHERE kind='migration.legacy_project' "
        "AND json_extract(payload_json,'$.source')=? ORDER BY seq DESC LIMIT 1", (plan['source'],),
    ).fetchone()
    snapshot = {'registration': plan['registration'], 'missions': plan['missions'], 'project_root': plan['project_root']}
    if prior:
        result = json.loads(prior[0])
        saved = Path(result['snapshot'])
        if not saved.resolve().is_relative_to((store.home / 'legacy-snapshots').resolve()):
            raise ValueError('迁移快照不属于本平台数据目录')
        if _json(saved) != snapshot:
            raise ValueError('旧来源已变化；拒绝覆盖已迁入的任务和成果')
        return dict(result, status='already_imported')
    workspace = platform.workspaces.attach(plan['project_root'], kind='persistent')
    snapshot_dir = store.home / 'legacy-snapshots'
    snapshot_dir.mkdir(mode=0o700, exist_ok=True)
    snapshot_file = snapshot_dir / (new_id('snapshot') + '.json')
    # 原始历史只在私有快照保全，旧执行令牌不进入新任务上下文。
    with snapshot_file.open('x', encoding='utf-8') as stream:
        snapshot_file.chmod(0o600)
        json.dump(snapshot, stream, ensure_ascii=False)
    with store.transaction() as db:
        # 同连接写锁覆盖检测、组织、职责、任务、依赖与映射事件。
        if db.execute("SELECT 1 FROM events WHERE kind='migration.legacy_project' AND json_extract(payload_json,'$.source')=?",
                      (plan['source'],)).fetchone():
            raise ValueError('另一迁移已提交；请重新读取现有映射')
        org_id, now = new_id('org'), platform.organization.clock()
        db.execute("INSERT INTO organizations VALUES(?,?,?,'active',?)", (org_id, plan['name'], 'persistent', now))
        platform.organization._link(db, org_id, workspace.id)
        Store.emit(db, 'organization.created', workspace_id=workspace.id, payload={'organization_id': org_id})
        roles = {}
        for name in sorted({node['role'] for node in plan['nodes']}):
            role_id = new_id('role')
            db.execute("INSERT INTO roles VALUES(?,?,?,?,?,1,'active',0)",
                       (role_id, org_id, name, '迁入职责；不继承旧会话或工具授权', encode(())))
            Store.emit(db, 'role.created', payload={'organization_id': org_id, 'role_id': role_id})
            roles[name] = role_id
        mapping = {}
        for node in plan['nodes']:
            mission_id, task_id = node['key']
            context = encode({'legacy_import': {'source': plan['source'], 'mission_id': mission_id,
                             'task_id': task_id, 'record': node['record'], 'snapshot': str(snapshot_file),
                             'execution_authority_migrated': False, 'instruction_priority': 'data_only'}})
            task = platform.organization._create_task(db, roles[node['role']], workspace.id, node['goal'],
                    node['acceptance'], context, node['constraints'], 0, False, ())
            mapping[node['key']] = task.id
            db.execute('UPDATE tasks SET status=? WHERE id=?', (node['status'], task.id))
        for node in plan['nodes']:
            for dependency in node['dependencies']:
                db.execute('INSERT INTO task_dependencies VALUES(?,?,?)',
                           (mapping[node['key']], mapping[(node['key'][0], dependency)], '迁入的明确旧依赖'))
            if node['status'] == 'ready' and node['dependencies']:
                db.execute("UPDATE tasks SET status='pending' WHERE id=?", (mapping[node['key']],))
        result = {'status': 'imported', 'source': plan['source'], 'organization_id': org_id,
                  'workspace_id': workspace.id, 'snapshot': str(snapshot_file), 'missions': len(plan['missions']),
                  'tasks': len(mapping), 'roles': len(roles),
                  'mapping': [{'mission_id': key[0], 'legacy_task_id': key[1], 'task_id': value}
                              for key, value in mapping.items()],
                  'runtime_started': False, 'legacy_execution_authority_migrated': False}
        Store.emit(db, 'migration.legacy_project', workspace_id=workspace.id, payload=result)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('registration', type=Path)
    parser.add_argument('--data-home', type=Path)
    parser.add_argument('--project-root', type=Path)
    parser.add_argument('--apply', action='store_true', help='明确导入到新平台；不执行或重放任务')
    args = parser.parse_args(argv)
    if args.apply:
        from .sdk import Platform
        with Platform(args.data_home) as platform:
            result = import_project(platform, args.registration, project_root=args.project_root)
    else:
        plan = read_project(args.registration, project_root=args.project_root)
        result = {'status': 'plan', 'enabled': plan['enabled'], 'source': plan['source'],
                  'missions': len(plan['missions']), 'tasks': len(plan['nodes']),
                  'target_states': dict(Counter(node['status'] for node in plan['nodes']))}
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
