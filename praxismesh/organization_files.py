"""Explicit transactional organization-directory import reusing RoleFiles and existing object/provenance events."""
from __future__ import annotations

import json
import tomllib
from dataclasses import asdict
from pathlib import Path, PurePosixPath

from .core.store import Store, new_id
from .organization_role_files import RoleFiles, _definition, _read
from .tasks import text

_SCHEMA = 'agentos.organization/1'


def _manifest(directory):
    root = Path(directory).expanduser().absolute()
    if root.is_symlink() or not root.is_dir():
        raise ValueError('Organization directory must be an actual directory, not a symbolic link')
    root = root.resolve()
    try:
        document = tomllib.loads(_read(root / 'organization.toml', required=True))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f'Invalid organization.toml: {exc}') from exc
    if set(document) != {'schema', 'organization', 'roles'} or document['schema'] != _SCHEMA:
        raise ValueError(f'Organization declaration must contain only schema={_SCHEMA!r}, [organization] and [[roles]]')
    organization = document['organization']
    if not isinstance(organization, dict) or set(organization) - {'name', 'kind'} or 'name' not in organization:
        raise ValueError('organization accepts name/kind only, not models, commands, permissions or workspace paths')
    name = text(organization['name'], 'Organization name')
    kind = organization.get('kind', 'persistent')
    if len(name) > 200 or kind not in ('temporary', 'persistent'):
        raise ValueError('Organization name is limited to 200 characters; kind must be temporary or persistent')
    entries = document['roles']
    if not isinstance(entries, list) or not 1 <= len(entries) <= 100:
        raise ValueError('Organization declaration requires 1–100 explicit role directories; project code directories are not scanned')
    if (root / 'roles').is_symlink():
        raise ValueError('roles must not be a symbolic link')
    roles, paths, names = [], set(), set()
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) - {'directory', 'role_id'} or 'directory' not in entry:
            raise ValueError('Each roles entry accepts directory and optional role_id only')
        relative = text(entry['directory'], 'Role directory')
        parts = PurePosixPath(relative).parts
        if len(parts) != 2 or parts[0] != 'roles' or parts[1] in ('.', '..') or relative != '/'.join(parts):
            raise ValueError('Role directory must be roles/name, not an absolute path or cross-directory reference')
        role_root = root / relative
        if not role_root.resolve().is_relative_to(root):
            raise ValueError('Role directory must remain within the organization directory')
        definition = _definition(role_root)
        if definition[0] in paths or definition[1]['name'] in names:
            raise ValueError('Organization role directories and responsibility names must be unique')
        paths.add(definition[0])
        names.add(definition[1]['name'])
        role_id = text(entry['role_id'], 'role_id') if 'role_id' in entry else None
        roles.append((relative, role_id, definition))
    return root, {'name': name, 'kind': kind}, roles


class OrganizationFiles:
    def __init__(self, organization):
        self.organization = organization

    @staticmethod
    def template(directory, *, name='Organization', kind='persistent'):
        name = text(name, 'Organization name')
        if len(name) > 200 or kind not in ('temporary', 'persistent'):
            raise ValueError('Organization name is limited to 200 characters; kind must be temporary or persistent')
        root = Path(directory).expanduser().absolute()
        root.mkdir(mode=0o700)
        (root / 'roles').mkdir(mode=0o700)
        RoleFiles.template(root / 'roles' / 'generalist')
        quoted = json.dumps(name, ensure_ascii=False).replace('\x7f', '\\u007f')
        (root / 'organization.toml').write_text(
            f'schema = "{_SCHEMA}"\n\n[organization]\nname = {quoted}\nkind = "{kind}"\n'
            '\n[[roles]]\ndirectory = "roles/generalist"\n', encoding='utf-8')
        return {'directory': str(root), 'schema': _SCHEMA, 'applied': False,
                'native_permissions_changed': False}

    def apply(self, directory, *, organization_id=None, workspace_id=None):
        root, definition, roles = _manifest(directory)
        service = self.organization
        with service.store.transaction() as db:
            if organization_id is None:
                origins = db.execute(
                    "SELECT DISTINCT json_extract(payload_json,'$.organization_id') FROM events "
                    "WHERE kind='organization.files_applied' AND json_extract(payload_json,'$.directory')=? LIMIT 2",
                    (str(root),)).fetchall()
                if len(origins) > 1:
                    raise ValueError('This directory serves multiple organizations; specify organization_id explicitly')
                organization_id = origins[0][0] if origins else None
            changed = organization_id is None
            if organization_id is None:
                organization_id = new_id('org')
                db.execute("INSERT INTO organizations VALUES(?,?,?,'active',?)",
                           (organization_id, definition['name'], definition['kind'], service.clock()))
                Store.emit(db, 'organization.created', workspace_id=workspace_id,
                           payload={'organization_id': organization_id, 'producer': 'organization_files'})
            else:
                current = service._active_org(organization_id)
                changed = (current.name, current.kind) != (definition['name'], definition['kind'])
                db.execute('UPDATE organizations SET name=?,kind=? WHERE id=?',
                           (definition['name'], definition['kind'], organization_id))
            if workspace_id is not None:
                linked = db.execute('SELECT 1 FROM organization_workspaces WHERE organization_id=? AND workspace_id=?',
                                    (organization_id, workspace_id)).fetchone()
                service._link(db, organization_id, workspace_id)
                changed = changed or linked is None
            prior = db.execute(
                "SELECT payload_json FROM events WHERE kind='organization.files_applied' "
                "AND json_extract(payload_json,'$.organization_id')=? AND json_extract(payload_json,'$.directory')=? "
                'ORDER BY seq DESC LIMIT 1', (organization_id, str(root))).fetchone()
            bindings = json.loads(prior[0])['role_bindings'] if prior else {}
            selected = set()
            for relative, explicit_id, _ in roles:
                recorded = bindings.get(relative)
                if recorded is not None and explicit_id is not None and recorded != explicit_id:
                    raise ValueError('The same role directory already binds another Role; migrate responsibilities through explicit organization evolution')
                identity = explicit_id or recorded
                if identity is not None and identity in selected:
                    raise ValueError('Multiple directories cannot overwrite one Role')
                if identity is not None:
                    selected.add(identity)
            imported = []
            files = RoleFiles(service)
            for relative, explicit_id, role_definition in roles:
                result = files._apply(db, organization_id, *role_definition,
                                      role_id=explicit_id or bindings.get(relative))
                imported.append(result)
                bindings[relative] = result['role']['id']
                changed = changed or result['changed']
            active_ids = {item['role']['id'] for item in imported}
            retained = sorted(set(bindings.values()) - active_ids)
            # Omitted roles retain provenance/responsibilities; file edits do not authorize revocation, migration or deletion.
            Store.emit(db, 'organization.files_applied', workspace_id=workspace_id,
                       payload={'organization_id': organization_id, 'directory': str(root),
                                'role_bindings': bindings, 'applied_directories': [item[0] for item in roles],
                                'native_permissions_changed': False})
            return {'organization': asdict(service.get(organization_id)), 'roles': imported,
                    'directory': str(root), 'retained_role_ids': retained, 'changed': changed,
                    'native_permissions_changed': False}
