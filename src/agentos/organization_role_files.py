"""显式导入可版本控制的角色声明；实时组织状态仍由 SQLite 唯一拥有。"""
from __future__ import annotations

import json
import os
import stat
import tomllib
from dataclasses import asdict
from pathlib import Path

from .core.store import Store, encode, new_id
from .tasks import text, texts

_SCHEMA = 'agentos.role/1'
_FIELDS = {'name', 'purpose', 'requirements', 'capacity', 'responsibilities', 'authority', 'scope', 'interfaces'}
_DETAILS = ('responsibilities', 'authority', 'scope', 'interfaces')
_MAX_FILE = 256_000


def _read(path, *, required=False):
    """不跟随文件链接、不阻塞 FIFO，也不执行输入目录中的代码。"""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if required:
            raise ValueError(f'角色文件不存在：{path.name}') from None
        return None
    except OSError as exc:
        raise ValueError(f'角色文件不可读取或为符号链接：{path.name}') from exc
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f'角色文件必须是普通文件：{path.name}')
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError(f'单个角色文件不能超过 {_MAX_FILE} 字节：{path.name}')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError(f'角色文件须为 UTF-8：{path.name}') from exc


def _definition(directory):
    root = Path(directory).expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError('角色目录必须是实际目录，不能是符号链接')
    root = root.resolve()
    try:
        document = tomllib.loads(_read(root / 'role.toml', required=True))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f'role.toml 格式错误：{exc}') from exc
    if set(document) != {'schema', 'role'} or document['schema'] != _SCHEMA:
        raise ValueError(f'role.toml 须仅含 schema={_SCHEMA!r} 与 [role]')
    role = document['role']
    if not isinstance(role, dict) or set(role) - _FIELDS or 'name' not in role:
        raise ValueError('role 只接受名称、目的、能力、席位和职责声明，不接受模型、命令或原生权限')
    name = text(role['name'], '角色名称')
    if len(name) > 200 or not isinstance(role.get('purpose', ''), str):
        raise ValueError('角色名称最多200字符，purpose 必须是文本')
    definition = {'name': name, 'purpose': role.get('purpose', ''), 'capacity': role.get('capacity', 1)}
    if type(definition['capacity']) is not int or definition['capacity'] < 1:
        raise ValueError('capacity 必须为正整数')
    for field in ('requirements', *_DETAILS):
        values = role.get(field, [])
        if not isinstance(values, list):
            raise ValueError(f'{field} 必须是文本数组')  # noqa: TRY004 -- 沿用 CLI 的输入错误契约。
        definition[field] = texts(values, field)
    memories = {}
    instructions = _read(root / 'instructions.md')
    if instructions is not None and instructions.strip():
        memories['instructions.md'] = ('instruction', instructions)
    knowledge = root / 'knowledge'
    if knowledge.is_symlink() or (knowledge.exists() and not knowledge.is_dir()):
        raise ValueError('knowledge 必须是实际目录，不能是符号链接')
    paths = sorted(knowledge.glob('*.md')) if knowledge.exists() else []
    if len(paths) > 100:
        raise ValueError('每次最多导入100个知识文件')
    for path in paths:
        content = _read(path, required=True)
        if content.strip():
            memories['knowledge/' + path.name] = ('knowledge', content)
    if sum(len(content.encode('utf-8')) for _, content in memories.values()) > 1_000_000:
        raise ValueError('角色指令和知识总计不能超过1000000字节')
    return root, definition, memories


class RoleFiles:
    """文件仅在明确 apply 时进入真源，不通过后台监视形成第二套状态。"""

    def __init__(self, organization):
        self.organization = organization

    @staticmethod
    def template(directory, *, name='Generalist'):
        name = text(name, '角色名称')
        if len(name) > 200:
            raise ValueError('角色名称最多200字符')
        root = Path(directory).expanduser().absolute()
        # mkdir 排他创建，既有空目录和用户文件也不覆盖。
        root.mkdir(mode=0o700)
        quoted = json.dumps(name, ensure_ascii=False).replace('\x7f', '\\u007f')
        (root / 'role.toml').write_text(
            f'schema = "{_SCHEMA}"\n\n[role]\nname = {quoted}\n'
            'purpose = ""\nrequirements = []\ncapacity = 1\n'
            'responsibilities = []\nauthority = []\nscope = []\ninterfaces = []\n', encoding='utf-8')
        (root / 'instructions.md').write_text('', encoding='utf-8')
        (root / 'knowledge').mkdir(mode=0o700)
        return {'directory': str(root), 'schema': _SCHEMA, 'applied': False,
                'native_permissions_changed': False}

    def apply(self, organization_id, directory, *, role_id=None):
        root, definition, memories = _definition(directory)
        service = self.organization
        prefix = 'role-file:' + str(root) + '/'
        imported, invalidated = [], []
        created_memory = False
        with service.store.transaction() as db:
            service._active_org(organization_id)
            now = service.clock()
            if role_id is None:
                role_id = new_id('role')
                before = None
            else:
                current = service.get_role(role_id)
                if current.organization_id != organization_id or current.status != 'active':
                    raise ValueError('更新目标必须是同组织中的有效 Role')
                before = {field: getattr(current, field) for field in _FIELDS}
                active = db.execute("SELECT agent_id FROM appointments WHERE role_id=? "
                                    "AND status IN ('active','switching') AND expires_at>?", (role_id, now)).fetchall()
                if len(active) > definition['capacity']:
                    raise ValueError('缩容会挤出有效任职，先显式处理任职')
                if any(not set(definition['requirements']) <= set(service.get_agent(row[0]).capabilities) for row in active):
                    raise ValueError('新能力需求不满足现有任职者，先显式处理任职或能力')
            conflict = db.execute('SELECT id FROM roles WHERE organization_id=? AND name=? AND id!=?',
                                  (organization_id, definition['name'], role_id)).fetchone()
            if conflict:
                raise ValueError('角色名称已存在；更新现有职责必须明确指定 role_id，不自动覆盖同名角色')
            if before is None:
                db.execute("INSERT INTO roles VALUES(?,?,?,?,?,?,'active',0)",
                           (role_id, organization_id, definition['name'], definition['purpose'],
                            encode(definition['requirements']), definition['capacity']))
            else:
                db.execute('UPDATE roles SET name=?,purpose=?,requirements_json=?,capacity=? WHERE id=?',
                           (definition['name'], definition['purpose'], encode(definition['requirements']),
                            definition['capacity'], role_id))
            db.execute('INSERT INTO role_details VALUES(?,?,?,?,?) ON CONFLICT(role_id) DO UPDATE SET '
                       'responsibilities_json=excluded.responsibilities_json,authority_json=excluded.authority_json,'
                       'scope_json=excluded.scope_json,interfaces_json=excluded.interfaces_json',
                       (role_id, *(encode(definition[field]) for field in _DETAILS)))
            previous = {row['source']: dict(row) for row in db.execute(
                "SELECT * FROM organization_memories WHERE organization_id=? AND scope='role' AND owner_id=? AND valid=1",
                (organization_id, role_id)) if row['source'].startswith(prefix)}
            for relative, (kind, content) in memories.items():
                source = prefix + relative
                old = previous.pop(source, None)
                if old and (old['kind'], old['content']) == (kind, content):
                    imported.append(old['id'])
                    continue
                if old:
                    db.execute('UPDATE organization_memories SET valid=0 WHERE id=?', (old['id'],))
                    invalidated.append(old['id'])
                identity = new_id('memory')
                created_memory = True
                db.execute('INSERT INTO organization_memories VALUES(?,?,\'role\',?,?,?,?,1,?,?)',
                           (identity, organization_id, role_id, content, source, kind, old['id'] if old else None, now))
                db.execute('INSERT INTO organization_memory_fts VALUES(?,?)', (identity, content))
                imported.append(identity)
            for old in previous.values():
                db.execute('UPDATE organization_memories SET valid=0 WHERE id=?', (old['id'],))
                invalidated.append(old['id'])
            changed = before != definition or bool(invalidated) or created_memory
            # 事件记录显式导入的来源，不声称任职、运行或原生权限已变化。
            Store.emit(db, 'role.files_applied', payload={'role_id': role_id, 'directory': str(root),
                       'memory_ids': imported, 'invalidated_memory_ids': invalidated,
                       'native_permissions_changed': False})
        return {'role': asdict(service.get_role(role_id)), 'memory_ids': imported,
                'invalidated_memory_ids': invalidated, 'directory': str(root),
                'changed': changed, 'native_permissions_changed': False}
