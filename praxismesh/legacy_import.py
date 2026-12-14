"""Import explicitly selected legacy project JSON into Core without importing frameworks, restoring sessions or executing tasks."""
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
        raise ValueError(f'Legacy record exceeds read budget: {path.name}')
    value = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(value, dict):
        raise ValueError('Legacy record must be a JSON object')
    return value


def _history(value):
    if isinstance(value, dict):
        return {key: _history(item) for key, item in value.items() if key not in _AUTHORITY}
    if isinstance(value, list):
        return [_history(item) for item in value]
    return value


def _acceptance(value, label):
    """Retain IDs/text from structured legacy acceptance without inferring unknown fields."""
    if not isinstance(value, (list, tuple)) or not value:
        raise ValueError(f'{label} must be a nonempty acceptance array')
    result, ids = [], set()
    for criterion in value:
        if isinstance(criterion, str):
            result.append(text(criterion, label))
        elif isinstance(criterion, dict) and set(criterion) == {'id', 'statement'}:
            identity = text(criterion['id'], f'{label} ID')
            statement = text(criterion['statement'], f'{label} body')
            if identity in ids:
                raise ValueError(f'{label} Duplicate ID')
            ids.add(identity)
            result.append(f'{identity}: {statement}')
        else:
            raise ValueError(f'{label} contains an unsupported acceptance structure')
    return tuple(result)


def _role(record):
    owner = record.get('owner')
    role = owner.get('role') if isinstance(owner, dict) else None
    return text(role, 'Legacy responsibility') if isinstance(role, str) and role.strip() else 'Responsibility awaiting confirmation'


def _state(record):
    status = text(record.get('status'), 'Legacy state')
    if status == 'DONE':
        return 'awaiting_acceptance'
    if status in {'CANCELLED', 'FAILED'}:
        return status.lower()
    if status in {'OPEN', 'READY', 'PROPOSED'} and not record.get('execution'):
        return 'ready'
    return 'blocked'


def read_project(registration, *, project_root=None):
    """Read-only full validation of known Mission/Task structures; disabled registrations stay disabled, missing acceptance is never guessed."""
    source = Path(registration).expanduser().resolve(strict=True)
    record = _json(source)
    if record.get('schema') != 'agentos.project/1' or type(record.get('enabled')) is not bool:
        raise ValueError('Unsupported legacy project registration')
    name = text(record.get('name'), 'Legacy project name')
    if not record['enabled']:
        return {'source': str(source), 'registration': record, 'nodes': [], 'missions': [], 'enabled': False}
    root = Path(project_root or record['project_root']).expanduser().resolve(strict=True)
    state = Path(record['state_root']).expanduser().resolve(strict=True)
    if not root.is_dir() or not state.is_dir():
        raise ValueError('Project/state roots must be existing directories')
    missions, nodes, identities = [], [], set()
    for path in sorted((state / 'missions').glob('*.json')):
        mission = _json(path)
        if mission.get('schema') != 'agentos.mission/1':
            raise ValueError(f'Unsupported Mission schema: {path.name}')
        mission_id = text(mission.get('mission_id'), 'Mission ID')
        acceptance = _acceptance(mission.get('acceptance'), 'Mission acceptance')
        constraints = texts(mission.get('constraints', []), 'Mission constraints')
        children = mission.get('tasks', [])
        if not isinstance(children, list):
            raise ValueError('Mission.tasks must be an array')
        missions.append(mission)
        records = [(None, mission), *[(child.get('task_id'), child) for child in children if isinstance(child, dict)]]
        if len(records) != len(children) + 1:
            raise ValueError('Legacy Task must be an object')
        child_ids = {text(child.get('task_id'), 'Task ID') for child in children}
        if len(child_ids) != len(children):
            raise ValueError('Mission contains duplicate Task IDs')
        for task_id, item in records:
            if task_id is not None:
                task_id = text(task_id, 'Task ID')
            identity = (mission_id, task_id)
            if identity in identities:
                raise ValueError('Duplicate Mission/Task identity')
            identities.add(identity)
            own_acceptance = item.get('acceptance') or acceptance
            own_constraints = tuple(dict.fromkeys((*constraints, *texts(item.get('constraints', []), 'Task constraints'))))
            dependencies = texts(item.get('depends_on', []), 'Legacy dependency') if task_id is not None else tuple(sorted(child_ids))
            if any(dep not in child_ids or dep == task_id for dep in dependencies):
                raise ValueError('Legacy dependency is missing or self-referential; import cannot silently discard it')
            nodes.append({'key': identity, 'goal': text(item.get('goal'), 'Legacy task goal'),
                          'role': _role(item), 'acceptance': _acceptance(own_acceptance, 'Legacy task acceptance'),
                          'constraints': own_constraints, 'dependencies': dependencies,
                          'status': _state(item), 'record': _history(item)})
    # Reject dependency cycles before import; never disguise permanently blocked tasks as a ready takeover queue.
    graph = {node['key']: [(node['key'][0], dep) for dep in node['dependencies']] for node in nodes}
    visiting, visited = set(), set()
    def visit(identity):
        if identity in visiting:
            raise ValueError('Legacy task dependency cycle')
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
    """Atomic per-project import into one source of truth; repeated imports reuse mappings, source changes cannot overwrite new progress."""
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
            raise ValueError('Migration snapshot is outside this platform data directory')
        if _json(saved) != snapshot:
            raise ValueError('Legacy source changed; migrated tasks/deliverables cannot be overwritten')
        return dict(result, status='already_imported')
    workspace = platform.workspaces.attach(plan['project_root'], kind='persistent')
    snapshot_dir = store.home / 'legacy-snapshots'
    snapshot_dir.mkdir(mode=0o700, exist_ok=True)
    snapshot_file = snapshot_dir / (new_id('snapshot') + '.json')
    # Original history remains in private snapshots only; legacy execution tokens never enter new task context.
    with snapshot_file.open('x', encoding='utf-8') as stream:
        snapshot_file.chmod(0o600)
        json.dump(snapshot, stream, ensure_ascii=False)
    with store.transaction() as db:
        # One connection’s write lock covers detection, organization, responsibilities, tasks, dependencies and mapping events.
        if db.execute("SELECT 1 FROM events WHERE kind='migration.legacy_project' AND json_extract(payload_json,'$.source')=?",
                      (plan['source'],)).fetchone():
            raise ValueError('Another migration committed; reread existing mappings')
        org_id, now = new_id('org'), platform.organization.clock()
        db.execute("INSERT INTO organizations VALUES(?,?,?,'active',?)", (org_id, plan['name'], 'persistent', now))
        platform.organization._link(db, org_id, workspace.id)
        Store.emit(db, 'organization.created', workspace_id=workspace.id, payload={'organization_id': org_id})
        roles = {}
        for name in sorted({node['role'] for node in plan['nodes']}):
            role_id = new_id('role')
            db.execute("INSERT INTO roles VALUES(?,?,?,?,?,1,'active',0)",
                       (role_id, org_id, name, 'Imported responsibility without inherited sessions/tool authorization', encode(())))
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
                           (mapping[node['key']], mapping[(node['key'][0], dependency)], 'Explicitly imported legacy dependency'))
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
    parser.add_argument('--apply', action='store_true', help='Explicit import into the new platform without task execution/replay')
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
