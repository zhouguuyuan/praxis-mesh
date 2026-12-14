"""Explicit organization evolution: migrate responsibilities in one database without automatic restructuring or deleting deliverables."""
from __future__ import annotations

from collections import Counter
import json

from .core.store import Store, encode, new_id
from .tasks import text, texts


class OrganizationEvolution:
    """Trusted host human-operation entry; Agent appointment tokens do not authorize organizational restructuring."""

    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _roles(self, identities):
        identities = texts(identities, 'role_ids', required=True)
        roles = [self.service.get_role(identity) for identity in identities]
        if len({role.organization_id for role in roles}) != 1:
            raise ValueError('Responsibilities may migrate within the same organization only')
        self.service._active_org(roles[0].organization_id)
        if any(role.status != 'active' for role in roles):
            raise ValueError('Only active roles can evolve; archived history cannot migrate again')
        return roles

    @staticmethod
    def _inventory(db, role_id):
        # Preserve all Task IDs/execution history; expired knowledge and revoked directives remain traceable in old roles.
        inventory = {
            'tasks': [row[0] for row in db.execute('SELECT task_id FROM role_tasks WHERE role_id=? ORDER BY task_id', (role_id,))],
            'memories': [row[0] for row in db.execute("SELECT id FROM organization_memories WHERE scope='role' AND owner_id=? AND valid=1 ORDER BY id", (role_id,))],
            'directives': [row[0] for row in db.execute("SELECT d.id FROM directives d WHERE d.role_id=? AND d.status IN ('active','unresolved') AND NOT EXISTS (SELECT 1 FROM directive_targets t WHERE t.directive_id=d.id) ORDER BY d.id", (role_id,))],
            'messages': [row[0] for row in db.execute('SELECT id FROM organization_messages WHERE role_id=? ORDER BY id', (role_id,))],
        }
        targets = [row[0] for row in db.execute("SELECT t.id FROM directive_targets t JOIN directives d ON d.id=t.directive_id WHERE t.role_id=? AND d.status IN ('active','unresolved') ORDER BY t.id", (role_id,))]
        if targets:
            inventory['directive_targets'] = targets
        return inventory

    def inventory(self, role_id):
        self.service.get_role(role_id)
        with self.store.transaction() as db:
            return self._inventory(db, role_id)

    def _new_role(self, db, org_id, definition):
        if not isinstance(definition, dict) or set(definition) - {'name', 'purpose', 'requirements', 'capacity', 'responsibilities', 'authority', 'scope', 'interfaces'}:
            raise ValueError('Role definitions accept name, purpose, capabilities, capacity and responsibility/permission/scope/service interfaces only')
        name = text(definition.get('name'), 'Role name')
        purpose = definition.get('purpose', '')
        if not isinstance(purpose, str):
            raise ValueError('purpose must be text')
        requirements = texts(definition.get('requirements', ()), 'Capability requirements')
        capacity = definition.get('capacity', 1)
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacity must be a positive integer')
        if db.execute('SELECT 1 FROM roles WHERE organization_id=? AND name=?', (org_id, name)).fetchone():
            raise ValueError('Role name already exists in the organization; old roles cannot be overwritten')
        identity = new_id('role')
        db.execute("INSERT INTO roles(id,organization_id,name,purpose,requirements_json,capacity,status,generation) VALUES(?,?,?,?,?,?,'active',0)",
                   (identity, org_id, name, purpose, encode(requirements), capacity))
        details = [encode(texts(definition.get(field, ()), field)) for field in ('responsibilities', 'authority', 'scope', 'interfaces')]
        db.execute('INSERT INTO role_details(role_id,responsibilities_json,authority_json,scope_json,interfaces_json) VALUES(?,?,?,?,?)', (identity, *details))
        Store.emit(db, 'role.created', payload={'organization_id': org_id, 'role_id': identity})
        return identity

    def _fence(self, db, roles):
        for role in roles:
            appointments = db.execute("SELECT id FROM appointments WHERE role_id=? AND status IN ('active','switching')", (role.id,)).fetchall()
            for appointment in appointments:
                self.service._invalidate(db, appointment[0], 'revoked')

    def _move(self, db, source_id, target_id, inventory):
        for task_id in inventory['tasks']:
            db.execute('UPDATE role_tasks SET role_id=? WHERE task_id=? AND role_id=?', (target_id, task_id, source_id))
            task = self.service.tasks.get(task_id)
            Store.emit(db, 'task.role_transferred', workspace_id=task.workspace_id, task_id=task.id,
                       payload={'source_role_id': source_id, 'target_role_id': target_id})
        for identity in inventory['memories']:
            db.execute("UPDATE organization_memories SET owner_id=? WHERE id=? AND scope='role' AND owner_id=?", (target_id, identity, source_id))
        for identity in inventory['directives']:
            db.execute('UPDATE directives SET role_id=? WHERE id=? AND role_id=?', (target_id, identity, source_id))
            db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,?,?,?)',
                       (identity, 'role_transferred', encode({'source_role_id': source_id, 'target_role_id': target_id}), self.service.clock()))
        for identity in inventory.get('directive_targets', ()):
            parent_id = db.execute('SELECT directive_id FROM directive_targets WHERE id=? AND role_id=?', (identity, source_id)).fetchone()[0]
            db.execute('UPDATE directive_targets SET role_id=? WHERE id=? AND role_id=?', (target_id, identity, source_id))
            db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,?,?,?)',
                       (parent_id, 'target_role_transferred', encode({'target_id': identity, 'source_role_id': source_id, 'target_role_id': target_id}), self.service.clock()))
        for identity in inventory['messages']:
            db.execute('UPDATE organization_messages SET role_id=? WHERE id=? AND role_id=?', (target_id, identity, source_id))
        Store.emit(db, 'role.responsibility_transferred', payload={
            'source_role_id': source_id, 'target_role_id': target_id,
            'records': inventory, 'authority': 'explicit_host_operation',
        })

    def _cleanup(self, role_ids):
        # Fencing is committed; handle affected roles only, never reclaim resources from other organizations.
        unknown = 0
        agents = set()
        for role_id in role_ids:
            rows = self.store.connection.execute("SELECT DISTINCT e.agent_id FROM executions e JOIN appointments a ON a.id=e.appointment_id WHERE a.role_id=? AND e.status='interrupted' AND e.cleanup IN ('active','unknown')", (role_id,))
            agents.update(row[0] for row in rows)
        for agent_id in agents:
            self.service._cleanup_pending(agent_id)
        for role_id in role_ids:
            unknown += self.store.connection.execute("SELECT count(*) FROM executions e JOIN appointments a ON a.id=e.appointment_id WHERE a.role_id=? AND e.cleanup='unknown'", (role_id,)).fetchone()[0]
        return unknown

    def resize(self, role_id, capacity):
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacity must be a positive integer')
        with self.store.transaction() as db:
            role = self._roles((role_id,))[0]
            # Expired records no longer occupy active seats; shrinking does not itself revoke appointments or confirm resource cleanup.
            active = db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status IN ('active','switching') AND expires_at>?",
                                (role_id, self.service.clock())).fetchone()[0]
            if capacity < active:
                raise ValueError('Target capacity is below active appointments; explicitly revoke selected appointments first, never evict randomly')
            db.execute('UPDATE roles SET capacity=? WHERE id=?', (capacity, role_id))
            Store.emit(db, 'role.resized', payload={'role_id': role_id, 'previous_capacity': role.capacity, 'capacity': capacity})
        return self.service.get_role(role_id)

    def merge(self, role_ids, name, purpose=''):
        """Merge into a new role, preserving original roles/appointments and Task/knowledge IDs."""
        with self.store.transaction() as db:
            roles = self._roles(role_ids)
            if len(roles) < 2:
                raise ValueError('Merge requires at least two distinct roles')
            inventories = {role.id: self._inventory(db, role.id) for role in roles}
            requirements = sorted({item for role in roles for item in role.requirements})
            definition = {'name': name, 'purpose': purpose, 'requirements': requirements}
            for field in ('responsibilities', 'authority', 'scope', 'interfaces'):
                definition[field] = sorted({item for role in roles for item in getattr(role, field)})
            target = self._new_role(db, roles[0].organization_id, definition)
            self._fence(db, roles)
            for role in roles:
                self._move(db, role.id, target, inventories[role.id])
                db.execute("UPDATE roles SET status='archived' WHERE id=?", (role.id,))
            Store.emit(db, 'roles.merged', payload={'source_role_ids': [role.id for role in roles], 'target_role_id': target})
        cleanup_unknown = self._cleanup([role.id for role in roles])
        return {'role': self.service.get_role(target), 'source_role_ids': [role.id for role in roles], 'cleanup_unknown': cleanup_unknown}

    def split(self, role_id, parts, assignments):
        """parts contains role definitions; assignments maps every inventory ID to a target name.

        General knowledge, directives and messages require explicit assignment, never indiscriminate directory/keyword broadcasts.
        Task-specific directives/messages follow their tasks; any omission/conflict rolls back the whole operation.
        """
        if not isinstance(parts, (list, tuple)) or len(parts) < 2 or not isinstance(assignments, dict):
            raise ValueError('split requires at least two role definitions and a complete assignments object')
        with self.store.transaction() as db:
            source = self._roles((role_id,))[0]
            inventory = self._inventory(db, role_id)
            required = {identity for identities in inventory.values() for identity in identities}
            if set(assignments) != required:
                raise ValueError('assignments must exactly cover inventory tasks, active knowledge, active directives and messages')
            targets = {}
            for part in parts:
                if not isinstance(part, dict):
                    raise ValueError('Each parts entry must be a role-definition object')
                for field in ('responsibilities', 'authority', 'scope', 'interfaces'):
                    if getattr(source, field) and field not in part:
                        raise ValueError(f'Source role has {field}; each split role must explicitly define its boundaries, optionally as empty arrays; permissions never expand automatically')
                identity = self._new_role(db, source.organization_id, {'requirements': source.requirements, **part})
                name = text(part.get('name'), 'Role name')
                if name in targets:
                    raise ValueError('Split target names must be unique')
                targets[name] = identity
            if any(not isinstance(value, str) or value not in targets for value in assignments.values()):
                raise ValueError('Each assignment must reference a role name in parts')
            # Keep task->role consistent with task-specific message/directive->role.
            for table, category in [('directives', 'directives'), ('directive_targets', 'directive_targets'), ('organization_messages', 'messages')]:
                for identity in inventory.get(category, ()):
                    task_id = db.execute(f'SELECT task_id FROM {table} WHERE id=?', (identity,)).fetchone()[0]
                    if task_id is not None and assignments.get(task_id) != assignments[identity]:
                        raise ValueError('Task-specific directives/messages must follow task ownership')
            self._fence(db, (source,))
            for name, target_id in targets.items():
                selected = {kind: [identity for identity in identities if assignments[identity] == name] for kind, identities in inventory.items()}
                self._move(db, role_id, target_id, selected)
            db.execute("UPDATE roles SET status='archived' WHERE id=?", (role_id,))
            Store.emit(db, 'role.split', payload={'source_role_id': role_id, 'target_role_ids': list(targets.values())})
        cleanup_unknown = self._cleanup((role_id,))
        return {'roles': [self.service.get_role(identity) for identity in targets.values()], 'source_role_id': role_id, 'cleanup_unknown': cleanup_unknown}

    def transfer(self, source_role_id, target_role_id):
        """Migrate all responsibilities to an existing role and archive the source, preserving Task, Execution and original-text IDs."""
        with self.store.transaction() as db:
            source, target = self._roles((source_role_id, target_role_id))
            inventory = self._inventory(db, source.id)
            self._fence(db, (source, target))
            requirements = sorted(set(source.requirements) | set(target.requirements))
            db.execute('UPDATE roles SET requirements_json=? WHERE id=?', (encode(requirements), target.id))
            details = [encode(sorted(set(getattr(source, field)) | set(getattr(target, field)))) for field in ('responsibilities', 'authority', 'scope', 'interfaces')]
            db.execute('INSERT INTO role_details(role_id,responsibilities_json,authority_json,scope_json,interfaces_json) VALUES(?,?,?,?,?) ON CONFLICT(role_id) DO UPDATE SET responsibilities_json=excluded.responsibilities_json,authority_json=excluded.authority_json,scope_json=excluded.scope_json,interfaces_json=excluded.interfaces_json', (target.id, *details))
            self._move(db, source.id, target.id, inventory)
            db.execute("UPDATE roles SET status='archived' WHERE id=?", (source.id,))
        return {'role': self.service.get_role(target.id), 'source_role_id': source.id, 'cleanup_unknown': self._cleanup((source.id, target.id))}

    def archive(self, org_id):
        """Stop organization execution while retaining all state; this is not GC and deletes no source or user deliverables."""
        with self.store.transaction() as db:
            organization = self.service._active_org(org_id)
            roles = self.service.roles(org_id)
            self._fence(db, roles)
            directives = db.execute("SELECT id FROM directives WHERE organization_id=? AND intent='directive' AND status IN ('active','unresolved')", (org_id,)).fetchall()
            for directive in directives:
                db.execute("UPDATE directives SET status='revoked' WHERE id=?", (directive[0],))
                db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,?,?,?)',
                           (directive[0], 'organization_archived', encode({'organization_id': org_id, 'authority': 'explicit_host_operation'}), self.service.clock()))
            db.execute("UPDATE roles SET status='archived' WHERE organization_id=?", (org_id,))
            db.execute("UPDATE organizations SET status='archived' WHERE id=?", (org_id,))
            Store.emit(db, 'organization.archived', payload={'organization_id': organization.id, 'source_deleted': False, 'work_deleted': False})
        return {'organization': self.service.get(org_id), 'cleanup_unknown': self._cleanup([role.id for role in roles]), 'source_deleted': False, 'work_deleted': False}

    def _project_map(self, org_id, workspace_id, document=None):
        self.service.get(org_id)
        self.service._workspace(org_id, workspace_id)
        workspace = self.store.connection.execute('SELECT root FROM workspaces WHERE id=?', (workspace_id,)).fetchone()
        if document is None:
            row = self.store.connection.execute('SELECT payload_json FROM project_maps WHERE workspace_id=?', (workspace_id,)).fetchone()
            document = json.loads(row[0]) if row else None
        if document is not None and (not isinstance(document, dict) or document.get('schema') != 'agentos.project-map/1' or document.get('root') != workspace['root']):
            raise ValueError('Project Map provenance differs from the organization workspace')
        return document

    @staticmethod
    def _areas(document):
        if document is None:
            return {}
        semantic = document.get('semantic', {})
        if semantic.get('model_understanding') not in {'analyzed', 'partial'}:
            return {}
        physical = document.get('physical', {})
        regions = {row['id'] for row in physical.get('regions', [])}
        paths = {row['path'] for row in physical.get('files', [])}
        areas = semantic.get('areas', [])
        if not isinstance(areas, list) or len(areas) > 100:
            raise ValueError('Semantic responsibility regions must be a bounded array')
        catalog = {}
        for area in areas:
            if not isinstance(area, dict):
                raise ValueError('Semantic responsibility regions must be objects')
            identity = text(area.get('id'), 'Semantic region ID')
            region_ids = texts(area.get('region_ids', ()), 'region_ids', required=True)
            source_paths = texts(area.get('source_paths', ()), 'source_paths', required=True)
            if identity in catalog or not set(region_ids) <= regions or not set(source_paths) <= paths:
                raise ValueError('Semantic-region provenance must reference actual regions/files in the current map')
            catalog[identity] = {'id': identity, 'name': text(area.get('name'), 'Region name'),
                                 'responsibility': text(area.get('responsibility'), 'Region responsibility'),
                                 'region_ids': sorted(region_ids), 'source_paths': sorted(source_paths)}
        return catalog

    @staticmethod
    def _source_refs(org_id, workspace_id, document, areas):
        global_architecture = (document or {}).get('semantic', {}).get('global_architecture') or {}
        return {'organization_id': org_id, 'workspace_id': workspace_id,
                'map_generated_at': (document or {}).get('generated_at'),
                'input_revision': global_architecture.get('input_revision'),
                'area_ids': sorted(area['id'] for area in areas),
                'region_ids': sorted({identity for area in areas for identity in area['region_ids']}),
                'source_paths': sorted({path for area in areas for path in area['source_paths']}),
                'area_definitions': sorted(areas, key=lambda area: area['id'])}

    def propose_roles(self, org_id, workspace_id, project_map=None):
        """Derive responsibility candidates from existing semantic partitions, without model calls or directory-based organization generation."""
        document = self._project_map(org_id, workspace_id, project_map)
        catalog = self._areas(document)
        proposals = []
        for area in catalog.values():
            proposals.append({'name': area['name'], 'purpose': area['responsibility'],
                              'responsibilities': [area['responsibility']], 'requirements': [], 'capacity': 1,
                              'authority': [], 'scope': list(area['source_paths']), 'interfaces': [],
                              'evidence': 'model_inference', 'needs_human_confirmation': True,
                              'source_refs': self._source_refs(org_id, workspace_id, document, [area])})
        if not proposals:
            proposals.append({'name': 'Generalist', 'purpose': 'Minimal continuing responsibility; no reliable semantic partition yet',
                              'responsibilities': [], 'requirements': [], 'capacity': 1,
                              'authority': [], 'scope': [], 'interfaces': [], 'evidence': 'unknown',
                              'needs_human_confirmation': True,
                              'source_refs': self._source_refs(org_id, workspace_id, document, [])})
        return {'schema': 'agentos.role-proposals/1', 'organization_id': org_id, 'workspace_id': workspace_id,
                'status': 'proposed' if catalog else 'unknown', 'needs_human_confirmation': True,
                'proposals': proposals, 'automatic_changes': False, 'runtime_verified': False}

    def apply_role_proposals(self, org_id, workspace_id, proposals, confirmed=False):
        """Apply selected responsibilities after explicit human confirmation; reject fabricated/stale map references."""
        if confirmed is not True:
            raise ValueError('Organization partition application requires explicit human confirmed=True; roles are not created automatically')
        if not isinstance(proposals, list) or not 1 <= len(proposals) <= 100:
            raise ValueError('proposals must contain1–100 responsibility candidates')
        definitions = {'name', 'purpose', 'requirements', 'capacity', 'responsibilities', 'authority', 'scope', 'interfaces'}
        with self.store.transaction() as db:
            self.service._active_org(org_id)
            document = self._project_map(org_id, workspace_id)
            catalog = self._areas(document)
            identities = []
            sources = []
            for proposal in proposals:
                if not isinstance(proposal, dict) or set(proposal) - definitions - {'evidence', 'needs_human_confirmation', 'source_refs'}:
                    raise ValueError('Responsibility candidate is not an object or contains unknown fields')
                refs = proposal.get('source_refs')
                if not isinstance(refs, dict):
                    raise ValueError('Responsibility candidates must retain original source_refs')
                area_ids = texts(refs.get('area_ids', ()), 'area_ids')
                if any(identity not in catalog for identity in area_ids) or (not area_ids and catalog):
                    raise ValueError('Candidate semantic region is stale or absent from the current map')
                expected = self._source_refs(org_id, workspace_id, document, [catalog[identity] for identity in area_ids])
                if refs != expected or proposal.get('evidence') != ('model_inference' if area_ids else 'unknown'):
                    raise ValueError('Candidate provenance is stale, altered or outside this organization/workspace')
                scope = texts(proposal.get('scope', ()), 'scope')
                if not set(scope) <= set(expected['source_paths']):
                    raise ValueError('Candidate scope cannot claim map evidence from unreferenced regions')
                identities.append(self._new_role(db, org_id, {key: proposal[key] for key in definitions if key in proposal}))
                sources.append(expected)
            Store.emit(db, 'organization.role_proposals_applied', workspace_id=workspace_id,
                       payload={'organization_id': org_id, 'role_ids': identities, 'source_refs': sources,
                                'authority': 'explicit_host_confirmation', 'automatic_changes': False})
        return {'roles': [self.service.get_role(identity) for identity in identities], 'automatic_changes': False}

    def metrics(self, org_id):
        """Snapshot of actual records; never infer tokens, costs, production quality or optimal organization structure."""
        self.service.get(org_id)
        result = []
        with self.store.transaction() as db:
            for role in self.service.roles(org_id):
                tasks = Counter(row[0] for row in db.execute('SELECT t.status FROM tasks t JOIN role_tasks rt ON rt.task_id=t.id WHERE rt.role_id=?', (role.id,)))
                messages = Counter(row[0] for row in db.execute('SELECT mode FROM organization_messages WHERE role_id=?', (role.id,)))
                outcomes = Counter(row[0] for row in db.execute('SELECT e.status FROM executions e JOIN appointments a ON a.id=e.appointment_id WHERE a.role_id=?', (role.id,)))
                active = db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status='active' AND expires_at>?", (role.id, self.service.clock())).fetchone()[0]
                reserved = db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status='switching' AND expires_at>?", (role.id, self.service.clock())).fetchone()[0]
                result.append({'role_id': role.id, 'status': role.status, 'capacity': role.capacity, 'active_appointments': active, 'reserved_appointments': reserved, 'tasks': dict(tasks), 'incoming_messages': dict(messages), 'execution_outcomes': dict(outcomes), 'unfinished': sum(count for state, count in tasks.items() if state not in {'done', 'succeeded', 'failed', 'cancelled'})})
            from .organization_usage import organization_usage
            usage = organization_usage(self.service, org_id)
        return {'organization_id': org_id, 'observed_at': usage['observed_at'], 'roles': result,
                'cost': usage['cost_usd'], 'cost_status': usage['cost_status'], 'usage': usage}

    def suggest(self, org_id):
        metrics = self.metrics(org_id)
        suggestions = []
        for role in metrics['roles']:
            if role['status'] != 'active':
                continue
            evidence = {'role_id': role['role_id'], 'tasks': role['tasks'], 'incoming_messages': role['incoming_messages']}
            if role['unfinished'] and not role['active_appointments'] and not role['reserved_appointments']:
                suggestions.append({'kind': 'assign_vacant_role', 'evidence': evidence})
            if role['tasks'].get('blocked', 0):
                suggestions.append({'kind': 'inspect_blocked_dependencies', 'evidence': evidence})
            if role['incoming_messages'].get('collaboration', 0):
                suggestions.append({'kind': 'inspect_service_boundary', 'evidence': evidence, 'detail': 'Collaboration records exist; professional judgment is required to decide whether they form a service. Counts alone do not justify merging/splitting'})
        return {'organization_id': org_id, 'observed_at': metrics['observed_at'], 'suggestions': suggestions, 'automatic_changes': False, 'decision_authority': 'human'}
