"""显式组织演化：在同一数据库迁移职责，不自动重组、不删除成果。"""
from __future__ import annotations

from collections import Counter
import json

from .core.store import Store, encode, new_id
from .tasks import text, texts


class OrganizationEvolution:
    """可信宿主人类操作入口；Agent 任职 token 不授予组织改组权限。"""

    def __init__(self, service):
        self.service = service
        self.store = service.store

    def _roles(self, identities):
        identities = texts(identities, 'role_ids', required=True)
        roles = [self.service.get_role(identity) for identity in identities]
        if len({role.organization_id for role in roles}) != 1:
            raise ValueError('只能在同一组织内迁移职责')
        self.service._active_org(roles[0].organization_id)
        if any(role.status != 'active' for role in roles):
            raise ValueError('只能演化有效角色，归档历史不能重复迁移')
        return roles

    @staticmethod
    def _inventory(db, role_id):
        # 所有任务均保留 ID 和执行历史；失效知识与撤销指令留在旧角色追溯。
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
            raise ValueError('角色定义仅接受名称、目的、能力、容量及职责/权限/范围/服务接口')
        name = text(definition.get('name'), '角色名称')
        purpose = definition.get('purpose', '')
        if not isinstance(purpose, str):
            raise ValueError('purpose 必须为文本')
        requirements = texts(definition.get('requirements', ()), '能力需求')
        capacity = definition.get('capacity', 1)
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacity 必须为正整数')
        if db.execute('SELECT 1 FROM roles WHERE organization_id=? AND name=?', (org_id, name)).fetchone():
            raise ValueError('组织中角色名称已经存在；不得覆盖旧角色')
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
        # fencing 已提交；只处理受影响角色，不能让组织调整回收其他组织资源。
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
            raise ValueError('capacity 必须为正整数')
        with self.store.transaction() as db:
            role = self._roles((role_id,))[0]
            # 到期记录不再占有效席位；缩容本身不回收任职或确认残留资源清理。
            active = db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status IN ('active','switching') AND expires_at>?",
                                (role_id, self.service.clock())).fetchone()[0]
            if capacity < active:
                raise ValueError('目标容量小于有效任职数；请先明确撤销哪些任职，不能随机驱逐')
            db.execute('UPDATE roles SET capacity=? WHERE id=?', (capacity, role_id))
            Store.emit(db, 'role.resized', payload={'role_id': role_id, 'previous_capacity': role.capacity, 'capacity': capacity})
        return self.service.get_role(role_id)

    def merge(self, role_ids, name, purpose=''):
        """合并到新角色；原角色和历史任职保留，任务及知识 ID 不变。"""
        with self.store.transaction() as db:
            roles = self._roles(role_ids)
            if len(roles) < 2:
                raise ValueError('合并至少需要两个不同角色')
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
        """parts 为角色定义数组；assignments 将 inventory 内每个 ID 映射到目标名称。

        泛化知识、指令和消息必须显式分配，不能按目录或关键词无差别广播。
        任务相关指令/消息必须跟随对应任务；任何漏项或冲突均整体回滚。
        """
        if not isinstance(parts, (list, tuple)) or len(parts) < 2 or not isinstance(assignments, dict):
            raise ValueError('split 需要至少两个角色定义及完整 assignments 对象')
        with self.store.transaction() as db:
            source = self._roles((role_id,))[0]
            inventory = self._inventory(db, role_id)
            required = {identity for identities in inventory.values() for identity in identities}
            if set(assignments) != required:
                raise ValueError('assignments 必须恰好覆盖 inventory 的任务、有效知识、有效指令和消息')
            targets = {}
            for part in parts:
                if not isinstance(part, dict):
                    raise ValueError('parts 中每项须为角色定义对象')
                for field in ('responsibilities', 'authority', 'scope', 'interfaces'):
                    if getattr(source, field) and field not in part:
                        raise ValueError(f'来源角色存在 {field}；各拆分角色必须显式定义其边界，可明确设为空数组，不自动扩大权限')
                identity = self._new_role(db, source.organization_id, {'requirements': source.requirements, **part})
                name = text(part.get('name'), '角色名称')
                if name in targets:
                    raise ValueError('拆分目标名称不能重复')
                targets[name] = identity
            if any(not isinstance(value, str) or value not in targets for value in assignments.values()):
                raise ValueError('每项 assignment 必须指向 parts 中的角色名称')
            # 保持 task->role 与 task-specific message/directive->role 一致。
            for table, category in [('directives', 'directives'), ('directive_targets', 'directive_targets'), ('organization_messages', 'messages')]:
                for identity in inventory.get(category, ()):
                    task_id = db.execute(f'SELECT task_id FROM {table} WHERE id=?', (identity,)).fetchone()[0]
                    if task_id is not None and assignments.get(task_id) != assignments[identity]:
                        raise ValueError('任务相关指令与消息必须跟随任务归属')
            self._fence(db, (source,))
            for name, target_id in targets.items():
                selected = {kind: [identity for identity in identities if assignments[identity] == name] for kind, identities in inventory.items()}
                self._move(db, role_id, target_id, selected)
            db.execute("UPDATE roles SET status='archived' WHERE id=?", (role_id,))
            Store.emit(db, 'role.split', payload={'source_role_id': role_id, 'target_role_ids': list(targets.values())})
        cleanup_unknown = self._cleanup((role_id,))
        return {'roles': [self.service.get_role(identity) for identity in targets.values()], 'source_role_id': role_id, 'cleanup_unknown': cleanup_unknown}

    def transfer(self, source_role_id, target_role_id):
        """将职责完整迁入已有角色并归档来源；不改 Task、Execution 或原文 ID。"""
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
        """停止组织执行、保留全部状态；不是 GC，不删除源码或用户成果。"""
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
            raise ValueError('Project Map 来源与组织工作空间不一致')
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
            raise ValueError('语义责任区域必须是有界数组')
        catalog = {}
        for area in areas:
            if not isinstance(area, dict):
                raise ValueError('语义责任区域须为对象')
            identity = text(area.get('id'), '语义区域 ID')
            region_ids = texts(area.get('region_ids', ()), 'region_ids', required=True)
            source_paths = texts(area.get('source_paths', ()), 'source_paths', required=True)
            if identity in catalog or not set(region_ids) <= regions or not set(source_paths) <= paths:
                raise ValueError('语义区域来源必须引用当前地图中的真实区域与文件')
            catalog[identity] = {'id': identity, 'name': text(area.get('name'), '区域名称'),
                                 'responsibility': text(area.get('responsibility'), '区域职责'),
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
        """从已有语义区划提职责候选；不调用模型，不按目录直接生成组织。"""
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
            proposals.append({'name': 'Generalist', 'purpose': '最小持续职责；尚无可靠语义区划',
                              'responsibilities': [], 'requirements': [], 'capacity': 1,
                              'authority': [], 'scope': [], 'interfaces': [], 'evidence': 'unknown',
                              'needs_human_confirmation': True,
                              'source_refs': self._source_refs(org_id, workspace_id, document, [])})
        return {'schema': 'agentos.role-proposals/1', 'organization_id': org_id, 'workspace_id': workspace_id,
                'status': 'proposed' if catalog else 'unknown', 'needs_human_confirmation': True,
                'proposals': proposals, 'automatic_changes': False, 'runtime_verified': False}

    def apply_role_proposals(self, org_id, workspace_id, proposals, confirmed=False):
        """显式人类确认后应用所选职责，拒绝伪造或过时的地图引用。"""
        if confirmed is not True:
            raise ValueError('应用组织区划必须由人类显式 confirmed=True，不自动创建角色')
        if not isinstance(proposals, list) or not 1 <= len(proposals) <= 100:
            raise ValueError('proposals 必须是 1–100 项职责候选数组')
        definitions = {'name', 'purpose', 'requirements', 'capacity', 'responsibilities', 'authority', 'scope', 'interfaces'}
        with self.store.transaction() as db:
            self.service._active_org(org_id)
            document = self._project_map(org_id, workspace_id)
            catalog = self._areas(document)
            identities = []
            sources = []
            for proposal in proposals:
                if not isinstance(proposal, dict) or set(proposal) - definitions - {'evidence', 'needs_human_confirmation', 'source_refs'}:
                    raise ValueError('职责候选含未知字段或不是对象')
                refs = proposal.get('source_refs')
                if not isinstance(refs, dict):
                    raise ValueError('职责候选必须保留原始 source_refs')
                area_ids = texts(refs.get('area_ids', ()), 'area_ids')
                if any(identity not in catalog for identity in area_ids) or (not area_ids and catalog):
                    raise ValueError('职责候选的语义区域已失效或不属于当前地图')
                expected = self._source_refs(org_id, workspace_id, document, [catalog[identity] for identity in area_ids])
                if refs != expected or proposal.get('evidence') != ('model_inference' if area_ids else 'unknown'):
                    raise ValueError('职责候选来源已过时、被篡改或不属于当前组织/工作空间')
                scope = texts(proposal.get('scope', ()), 'scope')
                if not set(scope) <= set(expected['source_paths']):
                    raise ValueError('职责候选 scope 不能冒充未引用区域的地图证据')
                identities.append(self._new_role(db, org_id, {key: proposal[key] for key in definitions if key in proposal}))
                sources.append(expected)
            Store.emit(db, 'organization.role_proposals_applied', workspace_id=workspace_id,
                       payload={'organization_id': org_id, 'role_ids': identities, 'source_refs': sources,
                                'authority': 'explicit_host_confirmation', 'automatic_changes': False})
        return {'roles': [self.service.get_role(identity) for identity in identities], 'automatic_changes': False}

    def metrics(self, org_id):
        """真实记录的快照；不猜测 Token、费用、生产质量或最优组织结构。"""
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
                suggestions.append({'kind': 'inspect_service_boundary', 'evidence': evidence, 'detail': '存在协作记录；需要专业判断其是否可转为服务，计数本身不能证明应合并或拆分'})
        return {'organization_id': org_id, 'observed_at': metrics['observed_at'], 'suggestions': suggestions, 'automatic_changes': False, 'decision_authority': 'human'}
