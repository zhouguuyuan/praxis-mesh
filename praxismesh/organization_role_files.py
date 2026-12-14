"""Explicit import of version-controlled role declarations; SQLite remains the sole owner of live organization state."""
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
    """Never follow links, block on FIFOs or execute input-directory code."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        if required:
            raise ValueError(f'Role file does not exist: {path.name}') from None
        return None
    except OSError as exc:
        raise ValueError(f'Role file is unreadable or a symbolic link: {path.name}') from exc
    with os.fdopen(fd, 'rb') as stream:
        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
            raise ValueError(f'Role file must be regular: {path.name}')
        raw = stream.read(_MAX_FILE + 1)
    if len(raw) > _MAX_FILE:
        raise ValueError(f'Single role file must not exceed {_MAX_FILE} bytes: {path.name}')
    try:
        return raw.decode('utf-8')
    except UnicodeDecodeError as exc:
        raise ValueError(f'Role file must be UTF-8: {path.name}') from exc


def _definition(directory):
    root = Path(directory).expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Role directory must be an actual directory, not a symbolic link')
    root = root.resolve()
    try:
        document = tomllib.loads(_read(root / 'role.toml', required=True))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f'Invalid role.toml: {exc}') from exc
    if set(document) != {'schema', 'role'} or document['schema'] != _SCHEMA:
        raise ValueError(f'role.toml must contain only schema={_SCHEMA!r} and [role]')
    role = document['role']
    if not isinstance(role, dict) or set(role) - _FIELDS or 'name' not in role:
        raise ValueError('role accepts name, purpose, capabilities, seats and responsibility declarations, not models, commands or native permissions')
    name = text(role['name'], 'Role name')
    if len(name) > 200 or not isinstance(role.get('purpose', ''), str):
        raise ValueError('Role name is limited to 200 characters; purpose must be text')
    definition = {'name': name, 'purpose': role.get('purpose', ''), 'capacity': role.get('capacity', 1)}
    if type(definition['capacity']) is not int or definition['capacity'] < 1:
        raise ValueError('capacity must be a positive integer')
    for field in ('requirements', *_DETAILS):
        values = role.get(field, [])
        if not isinstance(values, list):
            raise ValueError(f'{field} must be an array of text')  # noqa: TRY004 -- Preserve the CLI input-error contract.
        definition[field] = texts(values, field)
    memories = {}
    instructions = _read(root / 'instructions.md')
    if instructions is not None and instructions.strip():
        memories['instructions.md'] = ('instruction', instructions)
    knowledge = root / 'knowledge'
    if knowledge.is_symlink() or (knowledge.exists() and not knowledge.is_dir()):
        raise ValueError('knowledge must be an actual directory, not a symbolic link')
    paths = sorted(knowledge.glob('*.md')) if knowledge.exists() else []
    if len(paths) > 100:
        raise ValueError('Import at most 100 knowledge files per call')
    for path in paths:
        content = _read(path, required=True)
        if content.strip():
            memories['knowledge/' + path.name] = ('knowledge', content)
    if sum(len(content.encode('utf-8')) for _, content in memories.values()) > 1_000_000:
        raise ValueError('Role directives and knowledge together must not exceed 1000000 bytes')
    return root, definition, memories


class RoleFiles:
    """Files enter the source of truth only through explicit apply, never background watchers forming another state system."""

    def __init__(self, organization):
        self.organization = organization

    @staticmethod
    def template(directory, *, name='Generalist'):
        name = text(name, 'Role name')
        if len(name) > 200:
            raise ValueError('Role name is limited to 200 characters')
        root = Path(directory).expanduser().absolute()
        # Exclusive mkdir never overwrites existing empty directories or user files.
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
        definition = _definition(directory)
        with self.organization.store.transaction() as db:
            return self._apply(db, organization_id, *definition, role_id=role_id)

    def _apply(self, db, organization_id, root, definition, memories, *, role_id=None):
        """Caller holds a transaction on the same Store; organization-directory imports reuse role write contracts."""
        service = self.organization
        prefix = 'role-file:' + str(root) + '/'
        imported, invalidated = [], []
        created_memory = False
        service._active_org(organization_id)
        now = service.clock()
        if role_id is None:
            role_id = new_id('role')
            before = None
        else:
            current = service.get_role(role_id)
            if current.organization_id != organization_id or current.status != 'active':
                raise ValueError('Update target must be an active Role in the same organization')
            before = {field: getattr(current, field) for field in _FIELDS}
            active = db.execute("SELECT agent_id FROM appointments WHERE role_id=? "
                                "AND status IN ('active','switching') AND expires_at>?", (role_id, now)).fetchall()
            if len(active) > definition['capacity']:
                raise ValueError('Shrinking would displace active appointments; explicitly handle them first')
            if any(not set(definition['requirements']) <= set(service.get_agent(row[0]).capabilities) for row in active):
                raise ValueError('New capability requirements exclude current appointees; explicitly handle appointments or capabilities first')
        conflict = db.execute('SELECT id FROM roles WHERE organization_id=? AND name=? AND id!=?',
                              (organization_id, definition['name'], role_id)).fetchone()
        if conflict:
            raise ValueError('Role name exists; updating responsibilities requires explicit role_id, never automatic same-name overwrite')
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
        # Events record explicit import provenance, not changed appointments, execution or native permissions.
        Store.emit(db, 'role.files_applied', payload={'role_id': role_id, 'directory': str(root),
                   'memory_ids': imported, 'invalidated_memory_ids': invalidated,
                   'native_permissions_changed': False})
        return {'role': asdict(service.get_role(role_id)), 'memory_ids': imported,
                'invalidated_memory_ids': invalidated, 'directory': str(root),
                'changed': changed, 'native_permissions_changed': False}
