"""组织核心：事务化任职、角色队列、可恢复执行、离线消息与有来源记忆。"""
from __future__ import annotations

from dataclasses import asdict, dataclass
import logging
import json
import math
import time

from .core.models import Agent
from .core.organization import Organization, Role, Appointment, Execution, Message, Memory, normalize_directive_targets
from .core.store import Store, encode, new_id
from .tasks import TaskManager, text, texts
from .patrol_policy import HEADED_SUPER


@dataclass(frozen=True)
class HeadedClaim(Execution):
    patrol: dict


class TaskUnavailableError(ValueError):
    """当前任务不可认领；自动候选选择可继续，显式指定仍须拒绝。"""


class OrganizationService:
    def __init__(self, store: Store, *, clock=time.time, cleanup=None):
        self.store, self.clock, self.cleanup = store, clock, cleanup
        self.tasks = TaskManager(store, cleanup=cleanup)
        self.memory_retrieval = None
        self.patrol_factory = None
        self.on_patrol_claim = None

    def _row(self, table, identity):
        row = self.store.connection.execute(f"SELECT * FROM {table} WHERE id=?", (identity,)).fetchone()
        if row is None:
            raise ValueError(f"{table} 对象不存在：{identity}")
        return dict(row)

    def get(self, identity):
        return Organization(**self._row('organizations', identity))

    def get_role(self, identity):
        row = self._row('roles', identity)
        row['requirements'] = tuple(json.loads(row.pop('requirements_json')))
        details = self.store.connection.execute('SELECT * FROM role_details WHERE role_id=?', (identity,)).fetchone()
        if details:
            for field in ('responsibilities', 'authority', 'scope', 'interfaces'):
                row[field] = tuple(json.loads(details[field + '_json']))
        return Role(**row)

    def get_agent(self, identity):
        row = self._row('agents', identity)
        row['capabilities'] = tuple(json.loads(row.pop('capabilities_json')))
        return Agent(**row)

    def get_appointment(self, identity):
        return Appointment(**self._row('appointments', identity))

    def get_execution(self, identity):
        row = self._row('executions', identity)
        row['checkpoint'] = json.loads(row.pop('checkpoint_json'))
        return Execution(**row)

    def executions(self, task_id=None, agent_id=None):
        clauses, params = [], []
        if task_id is not None:
            self.tasks.get(task_id)
            clauses.append('task_id=?')
            params.append(task_id)
        if agent_id is not None:
            self.get_agent(agent_id)
            clauses.append('agent_id=?')
            params.append(agent_id)
        sql = 'SELECT id FROM executions'
        if clauses:
            sql += ' WHERE ' + ' AND '.join(clauses)
        sql += ' ORDER BY created_at,id'
        return [self.get_execution(row[0]) for row in self.store.connection.execute(sql, params)]

    def _active_org(self, identity):
        organization = self.get(identity)
        if organization.status != 'active':
            raise ValueError('组织已归档')
        return organization

    def _workspace(self, org_id, workspace_id):
        if not self.store.connection.execute('SELECT 1 FROM organization_workspaces WHERE organization_id=? AND workspace_id=?', (org_id, workspace_id)).fetchone():
            raise ValueError('工作空间未关联此组织')
        row = self.store.connection.execute('SELECT status FROM workspaces WHERE id=?', (workspace_id,)).fetchone()
        if row is None or row[0] == 'recycled':
            raise ValueError('工作空间不存在或已回收')

    @staticmethod
    def _ttl(ttl):
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not math.isfinite(ttl) or not 0 < ttl <= 86400:
            raise ValueError('Lease TTL 必须为 0 到 86400 之间的有限秒数')
        return ttl

    def create(self, name, kind='persistent', workspace_id=None):
        name = text(name, '组织名称')
        if kind not in {'temporary', 'persistent'}:
            raise ValueError('组织类型须为 temporary 或 persistent')
        identity = new_id('org')
        with self.store.transaction() as db:
            db.execute('INSERT INTO organizations VALUES(?,?,?,\'active\',?)', (identity, name, kind, self.clock()))
            if workspace_id is not None:
                self._link(db, identity, workspace_id)
            Store.emit(db, 'organization.created', workspace_id=workspace_id, payload={'organization_id': identity})
        return self.get(identity)

    def _link(self, db, org_id, workspace_id):
        row = db.execute('SELECT status FROM workspaces WHERE id=?', (workspace_id,)).fetchone()
        if row is None or row[0] == 'recycled':
            raise ValueError('工作空间不存在或已回收')
        db.execute('INSERT OR IGNORE INTO organization_workspaces VALUES(?,?)', (org_id, workspace_id))

    def link_workspace(self, org_id, workspace_id):
        with self.store.transaction() as db:
            self._active_org(org_id)
            self._link(db, org_id, workspace_id)
        return self.get(org_id)

    def list(self, workspace_id=None):
        query = 'SELECT id FROM organizations ORDER BY created_at,id'
        params = ()
        if workspace_id is not None:
            query = 'SELECT o.id FROM organizations o JOIN organization_workspaces w ON w.organization_id=o.id WHERE w.workspace_id=? ORDER BY o.created_at,o.id'
            params = (workspace_id,)
        return [self.get(row[0]) for row in self.store.connection.execute(query, params)]

    def create_role(self, org_id, name, purpose='', requirements=(), capacity=1):
        name, requirements = text(name, '角色名称'), texts(requirements, '能力需求')
        if type(capacity) is not int or capacity < 1:
            raise ValueError('capacity 必须为正整数，默认单席位')
        identity = new_id('role')
        with self.store.transaction() as db:
            self._active_org(org_id)
            db.execute('INSERT INTO roles VALUES(?,?,?,?,?,?,\'active\',0)', (identity, org_id, name, purpose, encode(requirements), capacity))
            Store.emit(db, 'role.created', payload={'organization_id': org_id, 'role_id': identity})
        return self.get_role(identity)

    def roles(self, org_id):
        self.get(org_id)
        return [self.get_role(row[0]) for row in self.store.connection.execute('SELECT id FROM roles WHERE organization_id=? ORDER BY name,id', (org_id,))]

    def agents(self, org_id):
        self.get(org_id)
        return [self.get_agent(row[0]) for row in self.store.connection.execute('SELECT id FROM agents WHERE organization_id=? ORDER BY id', (org_id,))]

    def register(self, org_id, workspace_id, runtime, model=None, capabilities=()):
        runtime, capabilities = text(runtime, 'runtime'), texts(capabilities, 'capabilities')
        if model is not None:
            model = text(model, 'model')
        identity = new_id('agent')
        with self.store.transaction() as db:
            self._active_org(org_id)
            self._workspace(org_id, workspace_id)
            db.execute('INSERT INTO agents VALUES(?,?,?,?,?,\'alive\',\'idle\',?,1,?)', (identity, org_id, workspace_id, runtime, model, self.clock(), encode(capabilities)))
            Store.emit(db, 'agent.registered', workspace_id=workspace_id, payload={'agent_id': identity, 'organization_id': org_id})
        return self.get_agent(identity)

    def _expire(self, db, now):
        expired = db.execute("SELECT id FROM appointments WHERE status IN ('active','switching') AND expires_at<=?", (now,)).fetchall()
        for row in expired:
            self._invalidate(db, row[0], 'expired')
        return len(expired)

    def _invalidate(self, db, appointment_id, status):
        appointment = self.get_appointment(appointment_id)
        db.execute('UPDATE appointments SET status=? WHERE id=?', (status, appointment_id))
        db.execute("UPDATE executions SET cleanup='unknown' WHERE appointment_id=? AND status='running' AND EXISTS (SELECT 1 FROM internal_executors i WHERE i.execution_id=executions.id AND i.status='active')", (appointment_id,))
        db.execute("UPDATE executions SET status='interrupted',updated_at=? WHERE appointment_id=? AND status='running'", (self.clock(), appointment_id))
        db.execute("UPDATE tasks SET status='interrupted',updated_at=? WHERE id IN (SELECT task_id FROM executions WHERE appointment_id=? AND status='interrupted') AND status='running'", (self.clock(), appointment_id))
        db.execute("UPDATE agents SET work_status='idle' WHERE id=?", (appointment.agent_id,))
        if status == 'expired':
            db.execute("UPDATE agents SET lifecycle='lost' WHERE id=? AND lifecycle='alive'", (appointment.agent_id,))
        Store.emit(db, 'appointment.' + status, payload={'appointment_id': appointment_id, 'agent_id': appointment.agent_id, 'role_id': appointment.role_id, 'token': appointment.token})

    def _appointment(self, identity, token):
        appointment = self.get_appointment(identity)
        agent, role = self.get_agent(appointment.agent_id), self.get_role(appointment.role_id)
        if type(token) is not int or appointment.token != token or appointment.status != 'active' or appointment.expires_at <= self.clock() or agent.lifecycle != 'alive' or role.status != 'active':
            raise PermissionError('任职已失效或 fencing token 过期，拒绝旧会话提交')
        self._active_org(role.organization_id)
        return appointment

    def _execution(self, execution_id, token):
        execution = self.get_execution(execution_id)
        appointment = self._appointment(execution.appointment_id, token)
        if execution.status != 'running' or execution.token != token or execution.agent_id != appointment.agent_id:
            raise PermissionError('执行不再有效，拒绝旧执行提交')
        return execution

    def runtime_binding(self, execution_id, token, task_id, runtime):
        execution = self._execution(execution_id, token)
        if execution.task_id != task_id or execution.run_id is not None:
            raise PermissionError('Execution 与 Task 不匹配或已绑定 Runtime')
        agent = self.get_agent(execution.agent_id)
        if runtime is not None and runtime != agent.runtime:
            raise ValueError('Runtime 与 Agent 登记不匹配，须显式更新 Agent 能力')
        return agent.runtime, agent.model

    @staticmethod
    def _subtask_status(status):
        return 'running' if status == 'active' else status

    def _subtask_record(self, row):
        payload = json.loads(row['result_json'])
        return {
            'key': row['native_id'],
            'goal': payload['goal'],
            'acceptance': list(payload['acceptance']),
            'context': payload.get('context', ''),
            'constraints': list(payload.get('constraints', ())),
            'status': self._subtask_status(row['status']),
            'run_id': payload.get('run_id'),
            'evidence': payload.get('evidence'),
            'error': payload.get('error'),
            'model': payload.get('model'),
            'replaces': payload.get('replaces'),
            'files': payload.get('files'),
            'heavy': payload.get('heavy', False),
        }

    def _subtask_row(self, execution_id, key):
        return self.store.connection.execute(
            "SELECT * FROM internal_executors WHERE execution_id=? AND kind='subtask' AND native_id=?",
            (execution_id, key),
        ).fetchone()

    def create_subtask(self, execution_id, token, *, key, goal, acceptance, context='', constraints=(),
                       sub=None, replaces=None, files=None, heavy=False):
        """登记一个稳定 key 的叶子；登记本身不启动 Runtime，也不重放历史失败。"""
        key, goal = text(key, 'subtask key'), text(goal, 'subtask goal')
        acceptance, constraints = texts(acceptance, 'subtask acceptance', required=True), texts(constraints, 'subtask constraints')
        if not isinstance(context, str) or len(context) > 64000:
            raise ValueError('subtask context 必须是长度不超过 64000 的文本')
        if sub is not None:
            sub = text(sub, 'sub')
        if replaces is not None:
            replaces = text(replaces, 'replaces')
            if replaces == key:
                raise ValueError('replaces 不能指向自身')
        from .delegation import check_capacity, leaf_scope
        files, heavy = leaf_scope(files, heavy)
        payload = {'key': key, 'goal': goal, 'acceptance': list(acceptance), 'context': context,
                   'constraints': list(constraints), 'model': sub, 'replaces': replaces,
                   'files': files, 'heavy': heavy}
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            existing = self._subtask_row(execution_id, key)
            if existing is not None:
                current = self._subtask_record(existing)
                if any(current[field] != value for field, value in payload.items()):
                    raise ValueError('相同 subtask key 的契约冲突；不能覆盖原叶子或重放失败')
                if existing['status'] in {'pending', 'active'}:
                    raise ValueError('此叶子已登记或在途，禁止重复启动')
                return current
            peers = db.execute("SELECT result_json FROM internal_executors WHERE execution_id=? "
                               "AND kind='subtask' AND status IN ('pending','active')", (execution_id,))
            check_capacity(payload, [json.loads(row[0]) for row in peers])
            if replaces is not None:
                previous = self._subtask_row(execution_id, replaces)
                if previous is None:
                    raise ValueError('replaces 必须指向同一父 Execution 的已登记叶子')
                if self._subtask_status(previous['status']) not in {'failed', 'blocked', 'unknown', 'cancelled'}:
                    raise ValueError('仅能用新 key 纠偏失败叶子；不自动重放成功或运行中的叶子')
            identity = new_id('internal')
            db.execute('INSERT INTO internal_executors VALUES(?,?,?,?,?,?)',
                       (identity, execution_id, key, 'subtask', 'pending', encode(payload)))
            Store.emit(db, 'subtask.created', task_id=execution.task_id,
                       payload={'execution_id': execution_id, 'key': key, 'replaces': replaces,
                                'automatic_replay': False})
            return self._subtask_record(self._row('internal_executors', identity))

    def subtasks(self, execution_id, token):
        execution = self._execution(execution_id, token)
        rows = self.store.connection.execute(
            "SELECT * FROM internal_executors WHERE execution_id=? AND kind='subtask' ORDER BY rowid",
            (execution.id,),
        )
        return [self._subtask_record(row) for row in rows]

    def mark_subtask_running(self, execution_id, token, key, run_id):
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            row = self._subtask_row(execution.id, key)
            if row is None or row['status'] != 'pending':
                raise ValueError('叶子未处于 pending，拒绝重复启动')
            payload = json.loads(row['result_json']) | {'run_id': run_id}
            db.execute("UPDATE internal_executors SET status='active',result_json=? WHERE id=?",
                       (encode(payload), row['id']))
        return row['id']

    def fail_subtask(self, execution_id, token, key, error):
        if not isinstance(error, dict):
            error = {'type': type(error).__name__, 'message': str(error)}
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            row = self._subtask_row(execution.id, text(key, 'subtask key'))
            if row is None:
                raise ValueError('叶子不存在')
            if row['status'] not in {'pending', 'active'}:
                return self._subtask_record(row)
            payload = json.loads(row['result_json']) | {'error': error, 'automatic_replay': False}
            db.execute("UPDATE internal_executors SET status='failed',result_json=? WHERE id=?", (encode(payload), row['id']))
            Store.emit(db, 'subtask.failed', task_id=execution.task_id,
                       payload={'execution_id': execution.id, 'key': row['native_id'], 'automatic_replay': False})
        return self._subtask_record(self._row('internal_executors', row['id']))

    def record_subtask_result(self, execution_id, token, key, run, status, result):
        if status not in {'succeeded', 'failed', 'blocked', 'cancelled', 'unknown'} or not isinstance(result, dict):
            raise ValueError('叶子必须保存明确终态和结构化收据')
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            row = self._subtask_row(execution.id, key)
            if row is None:
                raise ValueError('叶子不存在')
            if row['status'] not in {'pending', 'active'}:
                raise ValueError('叶子收据已终结，不得覆盖')
            payload = json.loads(row['result_json']) | {'run_id': run.id, 'receipt': result}
            if status != 'succeeded':
                payload['error'] = (result.get('error') or result.get('classification') or
                                    {'type': 'runtime_failure', 'message': status})
            db.execute('UPDATE internal_executors SET status=?,result_json=? WHERE id=?',
                       (status, encode(payload), row['id']))
            Store.emit(db, 'subtask.' + status, task_id=execution.task_id, run_id=run.id,
                       payload={'execution_id': execution.id, 'key': key, 'automatic_replay': False})
        return self._subtask_record(self._row('internal_executors', row['id']))

    def accept_subtask(self, execution_id, token, key, evidence):
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            row = self._subtask_row(execution.id, text(key, 'subtask key'))
            if row is None:
                raise ValueError('叶子不存在')
            current = self._subtask_record(row)
            expected = set(current['acceptance'])
            if (not isinstance(evidence, dict) or set(evidence) != expected
                    or any(not isinstance(value, str) or not value.strip() for value in evidence.values())):
                raise ValueError('叶子验收证据必须是恰好覆盖全部验收条件的非空文本对象')
            if current['status'] == 'accepted':
                if current.get('evidence') == evidence:
                    return current
                raise ValueError('叶子已验收，不能覆盖历史证据')
            if current['status'] != 'succeeded':
                raise ValueError('只有可信 Runtime 成功的叶子可逐项验收')
            payload = json.loads(row['result_json']) | {'evidence': evidence, 'accepted_at': self.clock()}
            db.execute("UPDATE internal_executors SET status='accepted',result_json=? WHERE id=?", (encode(payload), row['id']))
            Store.emit(db, 'subtask.accepted', task_id=execution.task_id, run_id=payload.get('run_id'),
                       payload={'execution_id': execution.id, 'key': row['native_id'], 'evidence': evidence})
        return self._subtask_record(self._row('internal_executors', row['id']))

    def subtask_context(self, execution_id, token):
        """只返回可继承的有效指令，不泄露父目标、收件箱、恢复状态或任职代次。"""
        with self.store.transaction(immediate=False):
            execution = self._execution(execution_id, token)
            appointment = self.get_appointment(execution.appointment_id)
            role = self.get_role(appointment.role_id)
            task = self.tasks.get(execution.task_id)
            instructions = []
            for scope, owner in [('organization', role.organization_id), ('workspace', task.workspace_id), ('role', role.id)]:
                rows = self.store.connection.execute(
                    "SELECT content,kind,source FROM organization_memories "
                    "WHERE organization_id=? AND scope=? AND owner_id=? AND valid=1 "
                    "AND kind IN ('instruction','constraint') ORDER BY created_at,id",
                    (role.organization_id, scope, owner),
                )
                instructions.extend(dict(row) for row in rows)
            directives = []
            for row in self.store.connection.execute(
                "SELECT content,source,intent FROM directives WHERE organization_id=? AND status='active' "
                "AND intent='directive' AND task_id IS NULL AND (role_id IS NULL OR role_id=?) ORDER BY created_at,id",
                (role.organization_id, role.id),
            ):
                directives.append(dict(row))
            return {'instructions': instructions, 'directives': directives}

    def _subtasks_ready_for_parent(self, db, execution_id):
        parent = db.execute(
            'SELECT g.runtime FROM executions e JOIN agents g ON g.id=e.agent_id WHERE e.id=?',
            (execution_id,),
        ).fetchone()
        rows = db.execute(
            "SELECT native_id,status,result_json FROM internal_executors WHERE execution_id=? AND kind='subtask' ORDER BY rowid",
            (execution_id,),
        ).fetchall()
        if not rows:
            return parent is None or parent['runtime'] != 'orchestra'
        replaced = {json.loads(row['result_json']).get('replaces') for row in rows}
        current = [row for row in rows if row['native_id'] not in replaced]
        return bool(current) and all(row['status'] == 'accepted' for row in current)

    def claim_runtime(self, task, runtime, model):
        """顶层宿主显式执行角色任务；任职及失败清理由组织层负责。"""
        role = self.get_role(task.owner_role_id)
        agent = self.register(role.organization_id, task.workspace_id, runtime, model=model)
        try:
            appointment = self.acquire(agent.id, role.id, ttl=60)
            execution = self.claim(appointment.id, appointment.token, task.id)
            assert execution is not None  # 指定 task.id 时，无法认领会抛 TaskUnavailableError。
        except BaseException:
            self.close_agent(agent.id)
            raise
        return execution.id, appointment.token, agent.id

    def record_runtime_result(self, execution_id, token, run, result):
        """和 Run 终态共用写事务；只有当前任职可提交清理、检查点与待验收状态。"""
        with self.store.atomic() as db:
            current = self._execution(execution_id, token)
            if current.run_id != run.id or current.task_id != run.task_id:
                raise PermissionError('Run 与组织 Execution 不匹配')
            cleanup = result['organization_cleanup']
            db.execute('UPDATE executions SET cleanup=?,updated_at=? WHERE id=?', (cleanup, self.clock(), execution_id))
            if cleanup == 'confirmed':
                db.execute("UPDATE internal_executors SET status='terminated' WHERE execution_id=? AND status='active'", (execution_id,))
            self.checkpoint(execution_id, token, current.checkpoint | {'runtime_result': result, 'run_id': run.id})
            status = result['classification']['status']
            if status == 'succeeded':
                db.execute("UPDATE agents SET work_status='waiting' WHERE id=?", (current.agent_id,))
                if result['organization_auto_agent']:
                    db.execute("UPDATE tasks SET status='awaiting_acceptance',updated_at=? WHERE id=?", (self.clock(), run.task_id))
                    Store.emit(db, 'task.awaiting_acceptance', workspace_id=self.get_agent(current.agent_id).workspace_id,
                               task_id=run.task_id, run_id=run.id,
                               payload={'execution_id': execution_id, 'authority': 'human_evidence_required'})
            elif cleanup == 'confirmed':
                self.finish(execution_id, token, 'interrupted' if status == 'unknown' else status)

    def interrupt_runtime(self, execution_id, token, cleanup):
        with self.store.atomic() as db:
            self._execution(execution_id, token)
            db.execute('UPDATE executions SET cleanup=?,updated_at=? WHERE id=?', (cleanup, self.clock(), execution_id))
            if cleanup != 'unknown':
                self.finish(execution_id, token, 'blocked' if cleanup == 'not_started' else 'interrupted')

    def _acquire(self, db, agent_id, role_id, ttl):
        # reap 的外部清理可能耗时；席位有效性须在认领写事务内再次确认。
        self._expire(db, self.clock())
        agent, role = self.get_agent(agent_id), self.get_role(role_id)
        self._active_org(role.organization_id)
        if agent.organization_id != role.organization_id or agent.lifecycle != 'alive' or role.status != 'active':
            raise ValueError('Agent/Role 必须同组织且存活/有效')
        if not set(role.requirements) <= set(agent.capabilities):
            raise ValueError('Agent 能力不满足角色需求；应显式升级或替换模型')
        if db.execute("SELECT 1 FROM appointments WHERE agent_id=? AND status IN ('active','switching')", (agent_id,)).fetchone():
            raise ValueError('Agent 已任职，不能同时持有两个有效 Appointment')
        if db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status IN ('active','switching')", (role_id,)).fetchone()[0] >= role.capacity:
            raise ValueError('Role 的有效席位已占用')
        if db.execute("SELECT 1 FROM executions WHERE agent_id=? AND cleanup='unknown'", (agent_id,)).fetchone():
            raise ValueError('旧执行资源尚未确认清理，不得启动新职责')
        token, identity = role.generation + 1, new_id('appointment')
        db.execute('UPDATE roles SET generation=? WHERE id=?', (token, role_id))
        db.execute('INSERT INTO appointments VALUES(?,?,?,?,?,\'active\')', (identity, agent_id, role_id, token, self.clock() + ttl))
        Store.emit(db, 'appointment.acquired', workspace_id=agent.workspace_id, payload={'appointment_id': identity, 'agent_id': agent_id, 'role_id': role_id, 'token': token})
        return identity

    def acquire(self, agent_id, role_id, ttl=60):
        ttl = self._ttl(ttl)
        # 失效回收独立提交；后续竞争失败不能复活旧任职。
        self.reap()
        with self.store.transaction() as db:
            identity = self._acquire(db, agent_id, role_id, ttl)
        return self.get_appointment(identity)

    def heartbeat(self, appointment_id, token, ttl: float = 60):
        ttl = self._ttl(ttl)
        with self.store.transaction() as db:
            appointment = self._appointment(appointment_id, token)
            db.execute('UPDATE appointments SET expires_at=? WHERE id=?', (self.clock() + ttl, appointment_id))
            db.execute('UPDATE agents SET heartbeat_at=? WHERE id=?', (self.clock(), appointment.agent_id))
        return self.get_appointment(appointment_id)

    def pulse(self, agent_id):
        with self.store.transaction() as db:
            agent = self.get_agent(agent_id)
            if agent.lifecycle != 'alive':
                raise PermissionError('失联 Agent 必须显式恢复，不能以旧心跳复活')
            db.execute('UPDATE agents SET heartbeat_at=? WHERE id=?', (self.clock(), agent_id))
        return self.get_agent(agent_id)

    def _cleanup_pending(self, agent_id=None):
        params = () if agent_id is None else (agent_id,)
        query = "SELECT id FROM executions WHERE status IN ('interrupted','cancelled') AND cleanup IN ('active','unknown')"
        if agent_id is not None:
            query += ' AND agent_id=?'
        executions = [self.get_execution(row[0]) for row in self.store.connection.execute(query, params)]
        for execution in executions:
            error = None
            try:
                result = self.cleanup(execution) if self.cleanup is not None else False
            except Exception as exc:
                result, error = False, {'type': type(exc).__name__, 'message': str(exc)}
            with self.store.transaction() as db:
                # 探测在事务外执行；迟到的失败不能撤销另一宿主已提交的清理事实。
                db.execute("UPDATE executions SET cleanup=? WHERE id=? AND cleanup IN ('active','unknown')", ('confirmed' if result is True else 'unknown', execution.id))
                if error is not None:
                    Store.emit(db, 'execution.cleanup_failed', task_id=execution.task_id, run_id=execution.run_id, payload={'execution_id': execution.id, 'error': error})
                if result is True:
                    db.execute("UPDATE internal_executors SET status='terminated' WHERE execution_id=? AND status='active'", (execution.id,))

    def reap(self, stale_after=300):
        stale_after = self._ttl(stale_after)
        with self.store.transaction() as db:
            expired = self._expire(db, self.clock())
            lost = db.execute("SELECT id FROM agents WHERE lifecycle='alive' AND heartbeat_at<=?", (self.clock() - stale_after,)).fetchall()
            for row in lost:
                for appointment in db.execute("SELECT id FROM appointments WHERE agent_id=? AND status IN ('active','switching')", (row[0],)).fetchall():
                    self._invalidate(db, appointment[0], 'expired')
                    expired += 1
                db.execute("UPDATE agents SET lifecycle='lost',work_status='idle' WHERE id=?", (row[0],))
                Store.emit(db, 'agent.lost', payload={'agent_id': row[0], 'reason': 'heartbeat_expired'})
        self._cleanup_pending()
        return {'expired': expired, 'lost': len(lost), 'cleanup_unknown': self.store.connection.execute("SELECT count(*) FROM executions WHERE cleanup='unknown'").fetchone()[0]}

    def release(self, appointment_id, token):
        with self.store.transaction() as db:
            appointment = self._appointment(appointment_id, token)
            self._invalidate(db, appointment_id, 'released')
        self._cleanup_pending(appointment.agent_id)
        return self.get_appointment(appointment_id)

    def revoke(self, appointment_id):
        with self.store.transaction() as db:
            appointment = self.get_appointment(appointment_id)
            if appointment.status in {'active', 'switching'}:
                self._invalidate(db, appointment_id, 'revoked')
        self._cleanup_pending(appointment.agent_id)
        return self.get_appointment(appointment_id)

    def switch(self, agent_id, role_id, ttl=60):
        ttl = self._ttl(ttl)
        self.reap()
        with self.store.transaction() as db:
            self._expire(db, self.clock())
            agent, target = self.get_agent(agent_id), self.get_role(role_id)
            self._active_org(target.organization_id)
            if agent.lifecycle != 'alive' or agent.organization_id != target.organization_id or target.status != 'active' or not set(target.requirements) <= set(agent.capabilities):
                raise ValueError('目标角色无效或能力不匹配')
            current = db.execute("SELECT id,role_id,status FROM appointments WHERE agent_id=? AND status IN ('active','switching')", (agent_id,)).fetchone()
            if current and current['role_id'] == role_id:
                if current['status'] == 'active':
                    return self.get_appointment(current['id'])
                identity = current['id']
            else:
                if db.execute("SELECT count(*) FROM appointments WHERE role_id=? AND status IN ('active','switching')", (role_id,)).fetchone()[0] >= target.capacity:
                    raise ValueError('目标角色席位已满，原任职保持不变')
                ongoing = db.execute("SELECT 1 FROM executions e WHERE e.agent_id=? AND (e.cleanup IN ('active','unknown') OR EXISTS (SELECT 1 FROM internal_executors i WHERE i.execution_id=e.id AND i.status='active'))", (agent_id,)).fetchone()
                if not ongoing:
                    if current:
                        self._invalidate(db, current['id'], 'released')
                    identity = self._acquire(db, agent_id, role_id, ttl)
                    return self.get_appointment(identity)
                if current:
                    self._invalidate(db, current['id'], 'released')
                # 同一事务 fence 旧职责并预留目标席位；外部清理期间不能被另一 Agent 抢走。
                identity, token = new_id('appointment'), target.generation + 1
                db.execute('UPDATE roles SET generation=? WHERE id=?', (token, role_id))
                db.execute("INSERT INTO appointments VALUES(?,?,?,?,?,'switching')", (identity, agent_id, role_id, token, self.clock() + ttl))
                Store.emit(db, 'appointment.switching', workspace_id=agent.workspace_id, payload={'appointment_id': identity, 'agent_id': agent_id, 'role_id': role_id, 'token': token})
        self._cleanup_pending(agent_id)
        with self.store.transaction() as db:
            pending = self.get_appointment(identity)
            agent, target = self.get_agent(agent_id), self.get_role(role_id)
            if pending.status != 'switching' or pending.expires_at <= self.clock() or agent.lifecycle != 'alive' or target.status != 'active' or not set(target.requirements) <= set(agent.capabilities):
                raise PermissionError('切换预留已失效，不能授予新任职')
            if db.execute("SELECT 1 FROM executions WHERE agent_id=? AND cleanup IN ('active','unknown')", (agent_id,)).fetchone():
                return pending  # 显式未知状态；核实清理后可再次 switch，不能伪称已任职。
            db.execute("UPDATE appointments SET status='active' WHERE id=?", (identity,))
            Store.emit(db, 'appointment.acquired', workspace_id=agent.workspace_id, payload={'appointment_id': identity, 'agent_id': agent_id, 'role_id': role_id, 'token': pending.token})
        return self.get_appointment(identity)

    def close_agent(self, agent_id):
        with self.store.transaction() as db:
            self.get_agent(agent_id)
            for row in db.execute("SELECT id FROM appointments WHERE agent_id=? AND status IN ('active','switching')", (agent_id,)).fetchall():
                self._invalidate(db, row[0], 'revoked')
            db.execute("UPDATE agents SET lifecycle='closed',work_status='idle' WHERE id=?", (agent_id,))
        self._cleanup_pending(agent_id)
        return self.get_agent(agent_id)

    def recover_agent(self, agent_id):
        self.reap()
        with self.store.transaction() as db:
            agent = self.get_agent(agent_id)
            self._active_org(agent.organization_id)
            self._workspace(agent.organization_id, agent.workspace_id)
            if agent.lifecycle == 'alive':
                raise ValueError('Agent 仍存活，不得另开旧身份会话')
            if db.execute("SELECT 1 FROM executions WHERE agent_id=? AND cleanup='unknown'", (agent_id,)).fetchone():
                raise ValueError('旧执行资源未知，须先由宿主确认清理')
            db.execute("UPDATE agents SET lifecycle='alive',work_status='idle',incarnation=incarnation+1,heartbeat_at=? WHERE id=?", (self.clock(), agent_id))
        return self.get_agent(agent_id)

    def archive_role(self, role_id):
        with self.store.transaction() as db:
            role = self.get_role(role_id)
            if db.execute("SELECT 1 FROM tasks t JOIN role_tasks rt ON rt.task_id=t.id WHERE rt.role_id=? AND t.status NOT IN ('done','succeeded','cancelled')", (role_id,)).fetchone():
                raise ValueError('角色仍有未交付工作，请先显式迁移或取消再归档')
            if (db.execute("SELECT 1 FROM directive_targets t JOIN directives d ON d.id=t.directive_id WHERE t.role_id=? AND d.status IN ('active','unresolved')", (role_id,)).fetchone()
                    or db.execute("SELECT 1 FROM directives WHERE role_id=? AND intent='directive' AND status IN ('active','unresolved')", (role_id,)).fetchone()):
                raise ValueError('角色仍有有效指令，请先显式迁移或撤销再归档')
            active = [row[0] for row in db.execute("SELECT id FROM appointments WHERE role_id=? AND status IN ('active','switching')", (role_id,))]
            for identity in active:
                self._invalidate(db, identity, 'revoked')
            db.execute("UPDATE roles SET status='archived' WHERE id=?", (role_id,))
        self._cleanup_pending()
        return self.get_role(role.id)

    def create_workspace_task(self, workspace_id, goal, context='', constraints=(), acceptance=(), *, role_id=None, slice_id=None):
        """普通用户入口也进入组织队列；默认职责是真实持久 Generalist，不是治理中介。"""
        goal, constraints, acceptance = text(goal, 'goal'), texts(constraints, 'constraints'), texts(acceptance, 'acceptance', required=True)
        if not isinstance(context, str):
            raise ValueError('context 必须为文本')
        if slice_id is not None:
            slice_id = text(slice_id, 'slice_id')
        with self.store.atomic() as db:
            workspace = db.execute('SELECT * FROM workspaces WHERE id=?', (workspace_id,)).fetchone()
            if workspace is None or workspace['status'] == 'recycled':
                raise ValueError('工作空间不存在或已回收')
            if role_id is None:
                organizations = db.execute("SELECT o.id FROM organizations o JOIN organization_workspaces w ON w.organization_id=o.id WHERE w.workspace_id=? AND o.status='active'", (workspace_id,)).fetchall()
                if len(organizations) > 1:
                    raise ValueError('工作空间关联多个组织，请明确选择目标 Role')
                if organizations:
                    org_id = organizations[0][0]
                else:
                    from pathlib import Path
                    org_id = new_id('org')
                    db.execute("INSERT INTO organizations VALUES(?,?,?,'active',?)", (org_id, Path(workspace['root']).name or 'Organization', 'temporary' if workspace['kind'] == 'temporary' else 'persistent', self.clock()))
                    self._link(db, org_id, workspace_id)
                    Store.emit(db, 'organization.created', workspace_id=workspace_id, payload={'organization_id': org_id, 'producer': 'workspace_task'})
                role = db.execute("SELECT id,status FROM roles WHERE organization_id=? AND name='Generalist'", (org_id,)).fetchone()
                if role is not None and role['status'] != 'active':
                    raise ValueError('默认 Generalist 已归档，请明确目标 Role，不复活旧职责')
                if role:
                    role_id = role['id']
                else:
                    role_id = new_id('role')
                    db.execute("INSERT INTO roles VALUES(?,?,? ,?,'[]',1,'active',0)", (role_id, org_id, 'Generalist', '处理尚未明确领域的已授权工作；不接管其他角色的职责'))
                    Store.emit(db, 'role.created', workspace_id=workspace_id, payload={'role_id': role_id, 'organization_id': org_id, 'producer': 'workspace_task'})
            task = self._create_task(db, role_id, workspace_id, goal, acceptance, context, constraints, 0, True, ())
            if slice_id is not None:
                db.execute('UPDATE tasks SET slice_id=? WHERE id=?', (slice_id, task.id))
            db.execute("UPDATE workspaces SET status='active',touched_at=? WHERE id=?", (self.clock(), workspace_id))
            return self.tasks.get(task.id)

    def accept_task(self, task_id, evidence):
        """人类宿主验收入口；不冒充失效 Agent 的带 token 提交。"""
        with self.store.atomic() as db:
            task = self.tasks.get(task_id)
            if task.owner_role_id is None or task.status in {'done','succeeded','cancelled'}:
                raise ValueError('任务不属于组织或已终结')
            if not isinstance(evidence, dict) or set(evidence) != set(task.acceptance) or any(not isinstance(v, str) or not v.strip() for v in evidence.values()):
                raise ValueError('人类验收证据必须恰好覆盖全部验收条件')
            if db.execute("SELECT 1 FROM runs WHERE task_id=? AND status IN ('pending','running')", (task_id,)).fetchone():
                raise ValueError('原生运行仍活跃，不能提前验收')
            execution_row = db.execute('SELECT e.id,r.status FROM executions e LEFT JOIN runs r ON r.id=e.run_id WHERE e.task_id=? ORDER BY e.created_at DESC,e.rowid DESC LIMIT 1', (task_id,)).fetchone()
            if execution_row is None or execution_row['status'] != 'succeeded':
                raise ValueError('仅有可信原生成功收据的任务可在此验收；人工执行用带 token 的 finish')
            execution = self.get_execution(execution_row['id'])
            if execution.cleanup != 'confirmed' or db.execute("SELECT 1 FROM internal_executors WHERE execution_id=? AND status='active'", (execution.id,)).fetchone():
                raise ValueError('实际执行资源尚未确认清理')
            if db.execute("SELECT 1 FROM execution_effects WHERE task_id=? AND status='unknown'", (task_id,)).fetchone():
                raise ValueError('不可逆外部操作状态未知，先核实再验收')
            db.execute("UPDATE tasks SET status='done',updated_at=? WHERE id=?", (self.clock(), task_id))
            db.execute("UPDATE executions SET status='done',updated_at=? WHERE id=?", (self.clock(), execution.id))
            db.execute("UPDATE agents SET work_status='idle' WHERE id=?", (execution.agent_id,))
            Store.emit(db, 'task.completed', workspace_id=task.workspace_id, task_id=task_id, run_id=execution.run_id, payload={'evidence': evidence, 'authority': 'human_host_attestation', 'execution_id': execution.id})
        return self.tasks.get(task_id)

    def adopt_task(self, task_id, role_id):
        """显式迁移既有平台任务；不猜测业务角色、不伪造历史执行 Agent。"""
        with self.store.transaction() as db:
            task, role = self.tasks.get(task_id), self.get_role(role_id)
            self._active_org(role.organization_id)
            self._workspace(role.organization_id, task.workspace_id)
            if role.status != 'active' or task.owner_role_id is not None:
                raise ValueError('仅能将未归属任务迁入有效角色，既有角色任务使用 reassign_task')
            if db.execute("SELECT 1 FROM runs WHERE task_id=? AND status IN ('pending','running')", (task_id,)).fetchone():
                raise ValueError('旧任务仍有活跃或孤儿 Run，须先核实停止并恢复状态')
            if db.execute(
                'SELECT 1 FROM task_dependencies d LEFT JOIN role_tasks rt ON rt.task_id=d.source_task_id '
                'LEFT JOIN roles r ON r.id=rt.role_id WHERE d.task_id=? '
                'AND (r.organization_id IS NULL OR r.organization_id!=?) LIMIT 1',
                (task_id, role.organization_id),
            ).fetchone():
                raise ValueError('迁移任务的依赖必须属于同一组织；请先显式迁移未归属依赖')
            status = {'succeeded': 'done', 'awaiting_acceptance': 'interrupted', 'unknown': 'interrupted'}.get(task.status, task.status)
            db.execute('INSERT INTO role_tasks VALUES(?,?,0,1)', (task_id, role_id))
            db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?', (status, self.clock(), task_id))
            self._refresh(db, role_id, workspace_id=task.workspace_id)
            Store.emit(db, 'task.adopted', workspace_id=task.workspace_id, task_id=task_id, payload={'role_id': role_id, 'previous_status': task.status, 'historical_agent': None, 'authority': 'explicit_host_operation'})
        return self.tasks.get(task_id)

    def create_task(self, role_id, workspace_id, goal, acceptance, context='', constraints=(), priority=0, human=False, dependencies=()):
        goal, acceptance, constraints = text(goal, 'goal'), texts(acceptance, 'acceptance', required=True), texts(constraints, 'constraints')
        dependencies = texts(dependencies, 'dependencies')
        if type(priority) is not int or type(human) is not bool or not isinstance(context, str):
            raise ValueError('priority/human/context 类型无效')
        with self.store.atomic() as db:
            return self._create_task(db, role_id, workspace_id, goal, acceptance, context, constraints, priority, human, dependencies)

    def _create_task(self, db, role_id, workspace_id, goal, acceptance, context, constraints, priority, human, dependencies):
        role = self.get_role(role_id)
        self._active_org(role.organization_id)
        self._workspace(role.organization_id, workspace_id)
        if role.status != 'active':
            raise ValueError('不能向已归档角色添加任务')
        identity, now = new_id('task'), self.clock()
        for dependency in dependencies:
            owner = db.execute('SELECT r.organization_id FROM role_tasks rt JOIN roles r ON r.id=rt.role_id WHERE rt.task_id=?', (dependency,)).fetchone()
            if owner is None or owner[0] != role.organization_id:
                raise ValueError('任务依赖必须属于同一组织')
        blocked = any(self.tasks.get(dep).status not in {'done', 'succeeded'} for dep in dependencies)
        db.execute('INSERT INTO tasks VALUES(?,?,?,?,?,?,?,?,?,?)', (identity, workspace_id, new_id('slice'), goal, context, encode(constraints), encode(acceptance), 'pending' if blocked else 'ready', now, now))
        db.execute('INSERT INTO role_tasks VALUES(?,?,?,?)', (identity, role_id, priority, int(human)))
        for dependency in dependencies:
            db.execute('INSERT INTO task_dependencies VALUES(?,?,?)', (identity, dependency, '显式角色任务依赖'))
        Store.emit(db, 'task.created', workspace_id=workspace_id, task_id=identity, payload={'role_id': role_id, 'goal': goal})
        return self.tasks.get(identity)

    def _refresh(self, db, role_id, *, workspace_id=None):
        """只刷新本次操作拥有的队列，不顺带推进其他角色或项目。"""
        query = """UPDATE tasks SET status='ready',updated_at=? WHERE status='pending'
          AND id IN (SELECT task_id FROM role_tasks WHERE role_id=?)
          AND NOT EXISTS (SELECT 1 FROM task_dependencies d JOIN tasks s ON s.id=d.source_task_id
                          WHERE d.task_id=tasks.id AND s.status NOT IN ('done','succeeded'))"""
        params = [self.clock(), role_id]
        if workspace_id is not None:
            query += ' AND workspace_id=?'
            params.append(workspace_id)
        db.execute(query, params)

    def queue(self, role_id, *, refresh=True):
        from contextlib import nullcontext
        if type(refresh) is not bool:
            raise ValueError('refresh 必须为明确 bool')
        self.get_role(role_id)
        with (self.store.transaction() if refresh else nullcontext(self.store.connection)) as db:
            if refresh:
                self._refresh(db, role_id)
            return self.tasks.role_queue(role_id)

    def claim(self, appointment_id, token, task_id=None):
        self.reap()
        with self.store.transaction() as db:
            appointment = self._appointment(appointment_id, token)
            agent = self.get_agent(appointment.agent_id)
            self._refresh(db, appointment.role_id, workspace_id=agent.workspace_id)
            params = [appointment.role_id, agent.workspace_id]
            query = "SELECT t.id FROM tasks t JOIN role_tasks rt ON rt.task_id=t.id WHERE rt.role_id=? AND t.workspace_id=? AND t.status IN ('ready','interrupted')"
            if task_id is not None:
                query += ' AND t.id=?'
                params.append(task_id)
            else:
                # 默认认领只选择可接管任务；旧任务保留待核实，不阻塞无关工作。
                query += " AND NOT EXISTS (SELECT 1 FROM executions e WHERE e.task_id=t.id AND (e.status='running' OR e.cleanup='unknown'))"
            query += ' ORDER BY rt.human DESC,rt.priority DESC,t.created_at,t.id LIMIT 1'
            row = db.execute(query, params).fetchone()
            if row is None:
                if task_id is not None:
                    raise TaskUnavailableError('任务不属于本任职、依赖未满足或不可认领')
                return None
            task_id = row[0]
            if db.execute("SELECT 1 FROM executions WHERE (task_id=? OR agent_id=?) AND (status='running' OR cleanup='unknown')", (task_id, agent.id)).fetchone():
                raise TaskUnavailableError('任务/Agent 已有执行或旧资源尚未清理')
            previous = db.execute('SELECT checkpoint_json FROM executions WHERE task_id=? ORDER BY created_at DESC,rowid DESC LIMIT 1', (task_id,)).fetchone()
            prior_runs = [row[0] for row in db.execute('SELECT id FROM runs WHERE task_id=? ORDER BY created_at,id', (task_id,))]
            recovery_data = json.loads(previous[0]) if previous else {}
            if prior_runs and not recovery_data.get('runtime_result'):
                recovery_data.setdefault('prior_run_ids', prior_runs)
            recovery = encode(recovery_data)
            identity, now = new_id('execution'), self.clock()
            db.execute('INSERT INTO executions VALUES(?,?,?,?,?,\'running\',?,NULL,\'not_started\',?,?)', (identity, task_id, agent.id, appointment_id, token, recovery, now, now))
            db.execute("UPDATE tasks SET status='running',updated_at=? WHERE id=?", (now, task_id))
            db.execute("UPDATE agents SET work_status='working' WHERE id=?", (agent.id,))
            Store.emit(db, 'execution.claimed', workspace_id=agent.workspace_id, task_id=task_id, payload={'execution_id': identity, 'agent_id': agent.id, 'role_id': appointment.role_id, 'token': token})
        execution = self.get_execution(identity)
        if HEADED_SUPER in agent.capabilities and self.patrol_factory is not None and not execution.run_id:
            from .patrol import PROTOCOL
            path = f'/api/executions/{identity}/patrol'
            descriptor = {'protocol': PROTOCOL, 'wait': path + '/wait', 'ack': path + '/ack',
                          'listening': True, 'delivery': 'inbox'}
            if self.on_patrol_claim is not None:
                try:
                    self.on_patrol_claim(execution)
                    descriptor['delivery'] = 'watch'
                except Exception:
                    # 认领已提交；不能把监听失败报告成任务未认领。
                    logging.getLogger(__name__).exception('巡检监听未启动，已认领的执行保留收件箱')
                    descriptor['delivery'] = 'watch_failed'
            return HeadedClaim(**vars(execution), patrol=descriptor)
        return execution

    def checkpoint(self, execution_id, token, data):
        if not isinstance(data, dict) or len(encode(data)) > 256_000:
            raise ValueError('检查点须为不超过 256000 字符的 JSON 对象')
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            db.execute('UPDATE executions SET checkpoint_json=?,updated_at=? WHERE id=?', (encode(data), self.clock(), execution_id))
            Store.emit(db, 'execution.checkpoint', task_id=execution.task_id, payload={'execution_id': execution_id})
        return self.get_execution(execution_id)

    def finish(self, execution_id, token, status, evidence=None):
        if status not in {'done', 'failed', 'blocked', 'interrupted', 'cancelled'}:
            raise ValueError('未知执行终态')
        with self.store.atomic() as db:
            execution = self._execution(execution_id, token)
            task = self.tasks.get(execution.task_id)
            if execution.cleanup in {'active', 'unknown'} or db.execute("SELECT 1 FROM internal_executors WHERE execution_id=? AND status='active'", (execution_id,)).fetchone():
                raise ValueError('须先回收实际 Runtime 与内部执行者')
            if status == 'done':
                if not isinstance(evidence, dict) or set(evidence) != set(task.acceptance) or any(not isinstance(v, str) or not v.strip() for v in evidence.values()):
                    raise ValueError('Done 必须提交恰好覆盖全部验收条件的真实证据')
                if not self._subtasks_ready_for_parent(db, execution_id):
                    raise ValueError('父 Execution 须等待所有当前叶子逐项验收，且至少有一项已成功派工')
                if db.execute("SELECT 1 FROM execution_effects WHERE task_id=? AND status='unknown'", (task.id,)).fetchone():
                    raise ValueError('外部不可逆操作状态未知，不能宣告完成')
            now = self.clock()
            db.execute('UPDATE executions SET status=?,updated_at=? WHERE id=?', (status, now, execution_id))
            db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?', (status, now, task.id))
            db.execute("UPDATE agents SET work_status='idle' WHERE id=?", (execution.agent_id,))
            Store.emit(db, 'execution.' + status, workspace_id=task.workspace_id, task_id=task.id, payload={'execution_id': execution_id, 'evidence': evidence, 'authority': 'caller_attestation'})
        return self.get_execution(execution_id)

    def internal(self, execution_id, token, native_id, kind='subagent'):
        if kind not in {'subagent', 'teammate', 'process'}:
            raise ValueError('内部执行者类型无效')
        native_id, identity = text(native_id, 'native_id'), new_id('internal')
        with self.store.transaction() as db:
            self._execution(execution_id, token)
            db.execute('INSERT INTO internal_executors VALUES(?,?,?,?,\'active\',\'{}\')', (identity, execution_id, native_id, kind))
        return {'id': identity, 'execution_id': execution_id, 'native_id': native_id, 'kind': kind, 'status': 'active'}

    def finish_internal(self, identity, token, result):
        if not isinstance(result, dict):
            raise ValueError('内部收据须为对象')
        with self.store.transaction() as db:
            row = self._row('internal_executors', identity)
            self._execution(row['execution_id'], token)
            if row['status'] != 'active':
                raise ValueError('内部执行者已结束')
            db.execute("UPDATE internal_executors SET status='done',result_json=? WHERE id=?", (encode(result), identity))
        return {'id': identity, 'status': 'done'}

    def prepare_effect(self, execution_id, token, operation_key, description):
        operation_key, description = text(operation_key, 'operation_key'), text(description, 'description')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            row = db.execute('SELECT * FROM execution_effects WHERE task_id=? AND operation_key=?', (execution.task_id, operation_key)).fetchone()
            if row:
                if row['status'] == 'unknown':
                    raise ValueError('不可逆外部操作状态未知，必须查询实际状态后 resolve_effect，禁止盲目重放')
                if row['status'] == 'not_applied':
                    db.execute("UPDATE execution_effects SET status='unknown',execution_id=?,evidence_json='{}' WHERE id=?", (execution_id, row['id']))
                    return self._row('execution_effects', row['id'])
                return dict(row)
            identity = new_id('effect')
            db.execute("INSERT INTO execution_effects VALUES(?,?,?,?,?,'unknown','{}')", (identity, execution.task_id, execution_id, operation_key, description))
        return self._row('execution_effects', identity)

    def resolve_effect(self, execution_id, token, operation_key, status, evidence):
        if status not in {'applied', 'not_applied'} or not isinstance(evidence, dict) or not evidence:
            raise ValueError('须提供实际状态 applied/not_applied 和查询证据')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            row = db.execute('SELECT id FROM execution_effects WHERE task_id=? AND operation_key=?', (execution.task_id, operation_key)).fetchone()
            if row is None:
                raise ValueError('外部操作不存在')
            db.execute('UPDATE execution_effects SET status=?,evidence_json=? WHERE id=?', (status, encode(evidence), row[0]))
        return self._row('execution_effects', row[0])

    def write_resource(self, execution_id, token, resource, content, expected_version=0):
        resource = text(resource, 'resource')
        if not isinstance(content, str) or type(expected_version) is not int or expected_version < 0:
            raise ValueError('资源内容/版本无效')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            task = self.tasks.get(execution.task_id)
            row = db.execute('SELECT version FROM resource_writes WHERE workspace_id=? AND resource=?', (task.workspace_id, resource)).fetchone()
            version = row[0] if row else 0
            if version != expected_version:
                raise ValueError(f'资源写入冲突：当前版本 {version}，请读取后合并')
            db.execute('INSERT INTO resource_writes VALUES(?,?,?,?,?) ON CONFLICT(workspace_id,resource) DO UPDATE SET version=excluded.version,content=excluded.content,execution_id=excluded.execution_id', (task.workspace_id, resource, version + 1, content, execution_id))
        return {'resource': resource, 'version': version + 1, 'content': content}

    def _message_row(self, identity):
        row = self._row('organization_messages', identity)
        # 旧数据可能只保存 task_id；按持久任务派生边界，不把缺失片误当公共消息。
        if row['task_id'] is not None and row['slice_id'] is None:
            row['slice_id'] = self.tasks.get(row['task_id']).slice_id
        # 来源属于发送时的执行，不随 Agent 切换或任务转移而改变。
        # 复用已提交事件与历史任职；普通 sender 标签不能证明组织身份。
        fields = ('sender_agent_id', 'sender_role_id', 'sender_execution_id', 'sender_appointment_id')
        row.update(dict.fromkeys(fields))
        sources = self.store.connection.execute(
            "SELECT DISTINCT e.agent_id AS sender_agent_id,a.role_id AS sender_role_id,"
            "e.id AS sender_execution_id,a.id AS sender_appointment_id "
            "FROM events v JOIN executions e ON e.id=CASE v.kind "
            "WHEN 'organization.requested' THEN json_extract(v.payload_json,'$.source_execution_id') "
            "WHEN 'message.replied' THEN json_extract(v.payload_json,'$.execution_id') END "
            "JOIN appointments a ON a.id=e.appointment_id AND a.agent_id=e.agent_id "
            "JOIN roles r ON r.id=a.role_id JOIN tasks t ON t.id=e.task_id "
            "WHERE json_extract(v.payload_json,'$.message_id')=? AND e.agent_id=? "
            "AND r.organization_id=? AND v.workspace_id=t.workspace_id AND ("
            "(v.kind='organization.requested' AND ?='request' AND v.task_id=e.task_id "
            "AND json_extract(v.payload_json,'$.target_task_id')=?) OR "
            "(v.kind='message.replied' AND ?='reply' AND e.task_id=? "
            "AND json_extract(v.payload_json,'$.reply_to') IS ?)) LIMIT 2",
            (identity, row['sender'], row['organization_id'], row['kind'], row['task_id'],
             row['kind'], row['task_id'], row['reply_to']),
        ).fetchall()
        if len(sources) == 1:
            row.update(dict(sources[0]))
        return row

    def send(self, org_id, role_id, content, sender='human', kind='inform', mode='collaboration', task_id=None, slice_id=None, reply_to=None):
        if kind not in {'inform', 'request', 'reply', 'propose', 'decide'} or mode not in {'collaboration', 'service', 'assistance'}:
            raise ValueError('消息类型/协作模式无效')
        content, sender, identity = text(content, 'content'), text(sender, 'sender'), new_id('message')
        with self.store.transaction() as db:
            self._active_org(org_id)
            if role_id is not None and self.get_role(role_id).organization_id != org_id:
                raise ValueError('目标角色不属于组织')
            if task_id is not None:
                owner = db.execute('SELECT role_id FROM role_tasks WHERE task_id=?', (task_id,)).fetchone()
                if owner is None or owner[0] != role_id:
                    raise ValueError('消息任务不属于目标角色')
                task = self.tasks.get(task_id)
                if slice_id is not None and task.slice_id != slice_id:
                    raise PermissionError('Task Slice 不匹配')
                slice_id = task.slice_id
            if reply_to is not None:
                parent = self._message_row(reply_to)
                if parent['organization_id'] != org_id or parent['slice_id'] != slice_id:
                    raise PermissionError('回复不能泄露其他组织/任务片的消息')
            db.execute('INSERT INTO organization_messages VALUES(?,?,?,?,?,?,?,?,?,?,\'unread\',?)', (identity, org_id, role_id, task_id, sender, kind, mode, content, slice_id, reply_to, self.clock()))
            if reply_to is not None and kind == 'reply':
                db.execute("UPDATE organization_messages SET status='handled' WHERE id=?", (reply_to,))
        return Message(**self._message_row(identity))

    def reply(self, execution_id, token, message_id, content):
        """由当前执行回复其职责/任务片内消息，身份来自有效任职而非调用参数。"""
        text(content, 'content')
        identity = new_id('message')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            appointment = self.get_appointment(execution.appointment_id)
            role = self.get_role(appointment.role_id)
            task = self.tasks.get(execution.task_id)
            parent = self._message_row(message_id)
            if (parent['organization_id'] != role.organization_id
                    or parent['role_id'] != role.id
                    or parent['task_id'] not in (None, task.id)
                    or parent['slice_id'] != task.slice_id):
                raise PermissionError('回复必须来自消息所属职责、任务和 Task Slice 的有效执行')
            db.execute('INSERT INTO organization_messages VALUES(?,?,?,?,?,?,?,?,?,?,\'unread\',?)',
                       (identity, role.organization_id, role.id, task.id, execution.agent_id,
                        'reply', parent['mode'], content, parent['slice_id'], message_id, self.clock()))
            db.execute("UPDATE organization_messages SET status='handled' WHERE id=?", (message_id,))
            Store.emit(db, 'message.replied', workspace_id=task.workspace_id,
                       payload={'message_id': identity, 'reply_to': message_id,
                                'execution_id': execution.id, 'agent_id': execution.agent_id,
                                'task_id': task.id})
        return Message(**self._message_row(identity))

    def inbox(self, role_id, slice_id=None):
        self.get_role(role_id)
        query = ('SELECT m.id FROM organization_messages m LEFT JOIN tasks t ON t.id=m.task_id '
                 'WHERE m.role_id=? AND ((m.task_id IS NULL AND m.slice_id IS NULL)')
        params = [role_id]
        if slice_id is not None:
            query += ' OR COALESCE(m.slice_id,t.slice_id)=?'
            params.append(slice_id)
        query += ') ORDER BY m.created_at,m.id'
        return [Message(**self._message_row(row[0])) for row in self.store.connection.execute(query, params)]

    def _memory_owner(self, org_id, scope, owner_id):
        self.get(org_id)
        valid = False
        if scope == 'organization':
            valid = owner_id == org_id
        elif scope == 'workspace':
            self._workspace(org_id, owner_id)
            valid = True
        elif scope == 'role':
            valid = self.get_role(owner_id).organization_id == org_id
        elif scope == 'agent':
            valid = self.get_agent(owner_id).organization_id == org_id
        elif scope == 'task':
            row = self.store.connection.execute('SELECT r.organization_id FROM role_tasks rt JOIN roles r ON rt.role_id=r.id WHERE rt.task_id=?', (owner_id,)).fetchone()
            valid = row is not None and row[0] == org_id
        if not valid:
            raise ValueError('记忆层级/所有者不属于组织')

    def remember(self, org_id, scope, owner_id, content, source, kind='knowledge', supersedes=None):
        content, source = text(content, 'content'), text(source, 'source')
        if kind not in {'knowledge', 'instruction', 'constraint'}:
            raise ValueError('记忆类型无效')
        with self.store.transaction() as db:
            return self._remember(db, org_id, scope, owner_id, content, source, kind, supersedes)

    def _remember(self, db, org_id, scope, owner_id, content, source, kind, supersedes):
        """调用方持有写事务，复用同一 Memory 归属与有效版本契约。"""
        identity = new_id('memory')
        self._memory_owner(org_id, scope, owner_id)
        if supersedes:
            previous = self._row('organization_memories', supersedes)
            if (previous['organization_id'], previous['scope'], previous['owner_id']) != (org_id, scope, owner_id):
                raise ValueError('只能在同一记忆归属内更新')
            if previous['valid'] != 1:
                raise ValueError('被更新的记忆已失效或已被替代；请读取当前有效版本后再更新')
            db.execute('UPDATE organization_memories SET valid=0 WHERE id=?', (supersedes,))
        db.execute('INSERT INTO organization_memories VALUES(?,?,?,?,?,?,?,?,?,?)', (identity, org_id, scope, owner_id, content, source, kind, 1, supersedes, self.clock()))
        db.execute('INSERT INTO organization_memory_fts VALUES(?,?)', (identity, content))
        return Memory(**self._row('organization_memories', identity))

    def learn(self, execution_id, token, content, *, supersedes=None):
        """当前任职显式保存可共享经验；不把模型产出变为指令或覆盖人工知识。"""
        content = text(content, 'content')
        if len(content) > 64000:
            raise ValueError('角色经验最多64000字符')
        if supersedes is not None:
            supersedes = text(supersedes, 'supersedes')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            appointment = self.get_appointment(execution.appointment_id)
            task = self.tasks.get(execution.task_id)
            if task.owner_role_id != appointment.role_id:
                raise PermissionError('任务已不属于当前职责，不能更新其角色知识')
            role = self.get_role(appointment.role_id)
            source = 'execution:' + execution.id
            previous = db.execute(
                "SELECT m.id FROM organization_memories m JOIN events e ON e.kind='role.knowledge_learned' "
                "AND json_extract(e.payload_json,'$.memory_id')=m.id "
                "WHERE m.organization_id=? AND m.scope='role' AND m.owner_id=? AND m.source=? "
                "AND m.content=? AND m.kind='knowledge' AND m.valid=1 AND m.supersedes IS ? "
                "AND json_extract(e.payload_json,'$.execution_id')=? LIMIT 1",
                (role.organization_id, role.id, source, content, supersedes, execution.id)).fetchone()
            if previous is not None:
                return Memory(**self._row('organization_memories', previous[0]))
            if supersedes is not None:
                previous = self._row('organization_memories', supersedes)
                origin = db.execute(
                    "SELECT 1 FROM events WHERE kind='role.knowledge_learned' "
                    "AND json_extract(payload_json,'$.memory_id')=? "
                    "AND ?='execution:'||json_extract(payload_json,'$.execution_id') LIMIT 1",
                    (supersedes, previous['source'])).fetchone()
                if previous['kind'] != 'knowledge' or origin is None:
                    raise ValueError('只能更新由 Execution 产生的普通知识，不能替代人工、文件知识或有效指令')
            memory = self._remember(db, role.organization_id, 'role', role.id, content, source, 'knowledge', supersedes)
            Store.emit(db, 'role.knowledge_learned', workspace_id=task.workspace_id, task_id=task.id,
                       run_id=execution.run_id, payload={'memory_id': memory.id, 'organization_id': role.organization_id,
                       'role_id': role.id, 'agent_id': execution.agent_id, 'execution_id': execution.id,
                       'supersedes': supersedes, 'data_only': True, 'native_permissions_changed': False})
            return memory

    def invalidate_memory(self, identity):
        with self.store.transaction() as db:
            self._row('organization_memories', identity)
            db.execute('UPDATE organization_memories SET valid=0 WHERE id=?', (identity,))
        return Memory(**self._row('organization_memories', identity))

    def memories(self, org_id, scope, owner_id, query=''):
        self._memory_owner(org_id, scope, owner_id)
        sql = 'SELECT m.id FROM organization_memories m WHERE m.organization_id=? AND m.scope=? AND m.owner_id=? AND m.valid=1'
        params = [org_id, scope, owner_id]
        if query.strip():
            sql += " AND (m.id IN (SELECT memory_id FROM organization_memory_fts WHERE organization_memory_fts MATCH ?) OR m.content LIKE ? ESCAPE '\\')"
            params.append('"' + query.replace('"', '""') + '"')
            literal = query.replace('\\', '\\\\').replace('%', '\\%').replace('_', '\\_')
            params.append('%' + literal + '%')
        sql += ' ORDER BY m.created_at,m.id LIMIT 100'
        ids = [row[0] for row in self.store.connection.execute(sql, params)]
        if query.strip() and self.memory_retrieval is not None:
            return self.memory_retrieval(org_id, scope, owner_id, query, ids)
        return [Memory(**self._row('organization_memories', identity)) for identity in ids]

    def build_context(self, execution_id, token):
        with self.store.transaction():
            execution = self._execution(execution_id, token)
            appointment = self.get_appointment(execution.appointment_id)
            role, agent = self.get_role(appointment.role_id), self.get_agent(execution.agent_id)
            task = self.tasks.get(execution.task_id)
            instructions = []
            for scope, owner in [('organization', role.organization_id), ('workspace', task.workspace_id), ('role', role.id), ('task', task.id), ('agent', agent.id)]:
                # 强制约束不经过检索排名或 LIMIT 截断。
                rows = self.store.connection.execute("SELECT * FROM organization_memories WHERE organization_id=? AND scope=? AND owner_id=? AND valid=1 AND kind IN ('instruction','constraint') ORDER BY created_at,id", (role.organization_id, scope, owner))
                instructions.extend(dict(row) for row in rows)
            directives = []
            for row in self.store.connection.execute("SELECT * FROM directives WHERE organization_id=? AND status='active' AND intent='directive' ORDER BY created_at,id", (role.organization_id,)):
                record = dict(row)
                targets = self.store.connection.execute('SELECT * FROM directive_targets WHERE directive_id=? ORDER BY position', (record['id'],)).fetchall()
                if targets:
                    for target in targets:
                        if (target['role_id'] == role.id and target['task_id'] in (None, task.id)
                                and target['workspace_id'] in (None, task.workspace_id)):
                            directives.append({**record, 'content': target['content'], 'role_id': target['role_id'],
                                               'task_id': target['task_id'], 'target_id': target['id']})
                elif (record['role_id'] in (None, role.id) and record['task_id'] in (None, task.id)
                      and record['workspace_id'] in (None, task.workspace_id)):
                    directives.append(record)
            context = {'organization': asdict(self.get(role.organization_id)), 'role': asdict(role), 'agent': asdict(agent), 'appointment': asdict(appointment), 'task': asdict(task), 'execution': asdict(execution), 'instructions': instructions, 'directives': directives, 'dependencies': self.tasks.dependencies(task.id), 'recovery': {'checkpoint': execution.checkpoint, 'effects': [dict(row) for row in self.store.connection.execute('SELECT * FROM execution_effects WHERE task_id=?', (task.id,))]}, 'inbox': [asdict(message) for message in self.inbox(role.id, task.slice_id)]}
            if self.patrol_factory and HEADED_SUPER in agent.capabilities and execution.run_id is None:
                context['patrol'] = self.patrol_factory().wait(execution_id, token, timeout=0, listening=True)
            return context

    def get_directive(self, identity):
        record = self._row('directives', identity)
        record['targets'] = [dict(row) for row in self.store.connection.execute(
            'SELECT * FROM directive_targets WHERE directive_id=? ORDER BY position', (identity,))]
        return record

    def intake(self, org_id, content, request_id, source='human', intent=None, role_id=None, workspace_id=None, received_by=None):
        text(content, 'content')
        request_id, source = text(request_id, 'request_id'), text(source, 'source')
        if intent is not None:
            intent = intent.lower()
            if intent not in {'question', 'task', 'directive', 'discussion'}:
                raise ValueError('意图必须为 Question/Task/Directive/Discussion')
        original_request = {'intent': intent, 'role_id': role_id, 'workspace_id': workspace_id, 'received_by': received_by}
        with self.store.transaction() as db:
            self._active_org(org_id)
            if received_by is not None:
                agent = self.get_agent(received_by)
                if agent.organization_id != org_id:
                    raise ValueError('接收 Agent 不属于此组织')
                # 接收者提供入口，不替代人类明确选择的职责或长期指令范围。
                if workspace_id is None and intent == 'task':
                    workspace_id = agent.workspace_id
            previous = db.execute('SELECT * FROM directives WHERE organization_id=? AND source=? AND request_id=?', (org_id, source, request_id)).fetchone()
            if previous:
                received = db.execute("SELECT detail_json FROM directive_records WHERE directive_id=? AND action='received' ORDER BY seq LIMIT 1", (previous['id'],)).fetchone()
                original = json.loads(received[0]).get('request') if received else None
                if original is not None:
                    conflict = original != original_request
                else:
                    conflict = ((role_id is not None and previous['role_id'] != role_id) or
                                (intent is not None and previous['intent'] != intent) or previous['received_by'] != received_by)
                if previous['content'] != content or conflict:
                    raise ValueError('相同来源/指令 ID 的内容冲突，不得覆盖原始指令')
                return dict(previous)
            if workspace_id is not None:
                self._workspace(org_id, workspace_id)
            if role_id is not None and self.get_role(role_id).organization_id != org_id:
                raise ValueError('目标角色不属于此组织')
            identity, task_id = new_id('directive'), None
            resolved = intent is not None and (role_id is not None or intent in {'directive', 'discussion'})
            if intent == 'task' and resolved:
                if workspace_id is None:
                    resolved = False
                else:
                    task_id = self._create_task(db, role_id, workspace_id, content, ('人类确认目标已交付',), '', (), 0, True, ()).id
            status = 'active' if resolved else 'unresolved'
            db.execute('INSERT INTO directives(id,organization_id,request_id,source,content,intent,role_id,task_id,status,supersedes,created_at,received_by,workspace_id) VALUES(?,?,?,?,?,?,?,?,?,NULL,?,?,?)', (identity, org_id, request_id, source, content, intent or 'unresolved', role_id, task_id, status, self.clock(), received_by, workspace_id))
            if resolved:
                self._intake_message(db, identity, org_id, role_id, task_id, source, content, intent)
            db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,\'received\',?,?)', (identity, encode({'status': status, 'request': original_request}), self.clock()))
        return self._row('directives', identity)

    def _intake_message(self, db, identity, org_id, role_id, task_id, source, content, intent):
        slice_id = self.tasks.get(task_id).slice_id if task_id is not None else None
        db.execute('INSERT INTO organization_messages VALUES(?,?,?,?,?,?,?,?,?,?,\'unread\',?)',
                   (new_id('message'), org_id, role_id, task_id, source, 'request' if intent in {'task', 'question'} else 'inform',
                    'assistance' if intent == 'question' else 'collaboration', content, slice_id, None, self.clock()))
        db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,\'routed\',?,?)',
                   (identity, encode({'role_id': role_id, 'task_id': task_id, 'intent': intent}), self.clock()))

    def _resolve_directive_targets(self, db, record, intent, targets, role_id, workspace_id, task_id, notify):
        if intent != 'directive' or role_id is not None or task_id is not None:
            raise ValueError('明确多职责指令不能与单角色、单任务或其他意图混用')
        requested = normalize_directive_targets(targets)
        org_id, identity = record['organization_id'], record['id']
        if workspace_id is not None:
            self._workspace(org_id, workspace_id)
        for target in requested:
            role = self.get_role(target['role_id'])
            if role.organization_id != org_id or role.status != 'active':
                raise ValueError('指令目标必须是同组织的有效职责')
            if target['task_id'] is not None:
                task = self.tasks.get(target['task_id'])
                if task.owner_role_id != role.id or (workspace_id is not None and task.workspace_id != workspace_id):
                    raise ValueError('指令目标任务与职责/工作空间不匹配')
        expected = [{**target, 'workspace_id': workspace_id} for target in requested]
        if record['status'] != 'unresolved':
            actual = [{key: item[key] for key in ('role_id', 'task_id', 'content', 'workspace_id')}
                      for item in record['targets']]
            if record['status'] == 'active' and record['intent'] == intent and actual == expected:
                return record
            raise ValueError('已处理的指令不能更换多职责范围或隐式变为全局')
        target_ids = []
        for position, target in enumerate(expected):
            target_id = new_id('directive_target')
            target_ids.append(target_id)
            db.execute('INSERT INTO directive_targets(id,directive_id,role_id,task_id,workspace_id,content,position) VALUES(?,?,?,?,?,?,?)',
                       (target_id, identity, target['role_id'], target['task_id'], target['workspace_id'], target['content'], position))
            if notify:
                message_id = new_id('message')
                slice_id = self.tasks.get(target['task_id']).slice_id if target['task_id'] is not None else None
                db.execute("INSERT INTO organization_messages VALUES(?,?,?,?,?,'inform','collaboration',?,?,NULL,'unread',?)",
                           (message_id, org_id, target['role_id'], target['task_id'], record['source'],
                            target['content'], slice_id, self.clock()))
                db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,?,?,?)',
                           (identity, 'routed', encode({'target_id': target_id, 'message_id': message_id,
                            'role_id': target['role_id'], 'task_id': target['task_id'], 'intent': intent}), self.clock()))
        db.execute("UPDATE directives SET intent='directive',role_id=NULL,task_id=NULL,status='active' WHERE id=?", (identity,))
        db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,?,?,?)',
                   (identity, 'resolved_targets', encode({'target_ids': target_ids, 'notify': notify}), self.clock()))
        return self.get_directive(identity)

    def resolve_intake(self, identity, intent, role_id=None, workspace_id=None, task_id=None, notify=True,
                       parent_appointment_id=None, parent_token=None, targets=None):
        if intent not in {'question', 'task', 'directive', 'discussion'}:
            raise ValueError('意图类型无效')
        with self.store.transaction() as db:
            record = self.get_directive(identity)
            self._active_org(record['organization_id'])
            if (parent_appointment_id is None) != (parent_token is None):
                raise ValueError('父任职与 token 必须成对提供')
            if parent_appointment_id is not None:
                parent = self._appointment(parent_appointment_id, parent_token)
                if self.get_role(parent.role_id).organization_id != record['organization_id']:
                    raise PermissionError('父任职不属于输入组织')
            if workspace_id is None:
                workspace_id = record['workspace_id']
            elif record['workspace_id'] not in (None, workspace_id):
                raise ValueError('不能覆盖输入已有的工作空间范围')
            if workspace_id is not None:
                self._workspace(record['organization_id'], workspace_id)
            if targets is not None or record['targets']:
                return self._resolve_directive_targets(db, record, intent, targets, role_id, workspace_id, task_id, notify)
            if role_id is None and task_id is not None:
                owner = db.execute('SELECT role_id FROM role_tasks WHERE task_id=?', (task_id,)).fetchone()
                role_id = owner[0] if owner else None
            if role_id is None:
                if intent not in {'directive', 'discussion'}:
                    raise ValueError('归属未明确，保留 unresolved 原文')
            else:
                role = self.get_role(role_id)
                if role.organization_id != record['organization_id'] or role.status != 'active':
                    raise ValueError('目标角色无效')
            if record['status'] != 'unresolved':
                if (record['status'] == 'active' and (record['intent'], record['role_id']) == (intent, role_id)
                        and (task_id is None or task_id == record['task_id'])
                        and workspace_id == record['workspace_id']):
                    return record
                raise ValueError('已处理/撤销指令不能重新解析、改变范围或覆盖')
            if task_id is not None:
                owner = db.execute('SELECT role_id FROM role_tasks WHERE task_id=?', (task_id,)).fetchone()
                if owner is None or owner[0] != role_id:
                    raise ValueError('Task 不属于目标角色')
                task = self.tasks.get(task_id)
                if workspace_id is not None and workspace_id != task.workspace_id:
                    raise ValueError('Task 不属于目标 Workspace')
                workspace_id = task.workspace_id
            elif intent == 'task':
                if workspace_id is None:
                    raise ValueError('正式任务须明确工作空间')
                task_id = self._create_task(db, role_id, workspace_id, record['content'], ('人类确认目标已交付',), '', (), 0, True, ()).id
            db.execute("UPDATE directives SET intent=?,role_id=?,task_id=?,workspace_id=?,status='active' WHERE id=?", (intent, role_id, task_id, workspace_id, identity))
            if notify:
                self._intake_message(db, identity, record['organization_id'], role_id, task_id, record['source'], record['content'], intent)
            else:
                db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,\'routed\',?,?)', (identity, encode({'intent': intent, 'role_id': role_id, 'task_id': task_id, 'notify': False}), self.clock()))
        return self.get_directive(identity)

    def override_directive(self, identity, replacement_id=None):
        with self.store.transaction() as db:
            previous = self._row('directives', identity)
            if replacement_id is not None:
                replacement = self._row('directives', replacement_id)
                if replacement['organization_id'] != previous['organization_id'] or replacement_id == identity:
                    raise ValueError('替代指令必须属于同组织且不同于旧指令')
                if replacement['intent'] != 'directive' or replacement['status'] != 'active':
                    raise ValueError('替代记录必须是当前有效的正式指令')
                if replacement['supersedes'] not in (None, identity):
                    raise ValueError('替代指令已有其他前序记录，不能覆盖历史关系')
                if previous['status'] == 'revoked' and replacement['supersedes'] == identity:
                    return previous
                db.execute('UPDATE directives SET supersedes=? WHERE id=?', (identity, replacement_id))
            elif previous['status'] == 'revoked':
                return previous
            db.execute("UPDATE directives SET status='revoked' WHERE id=?", (identity,))
            db.execute('INSERT INTO directive_records(directive_id,action,detail_json,created_at) VALUES(?,\'revoked\',?,?)', (identity, encode({'replacement_id': replacement_id}), self.clock()))
        return self._row('directives', identity)

    def configure_role(self, role_id, *, responsibilities=(), authority=(), scope=(), interfaces=()):
        values = [texts(value, field) for field, value in [('responsibilities', responsibilities), ('authority', authority), ('scope', scope), ('interfaces', interfaces)]]
        with self.store.transaction() as db:
            role = self.get_role(role_id)
            self._active_org(role.organization_id)
            db.execute('INSERT INTO role_details VALUES(?,?,?,?,?) ON CONFLICT(role_id) DO UPDATE SET responsibilities_json=excluded.responsibilities_json,authority_json=excluded.authority_json,scope_json=excluded.scope_json,interfaces_json=excluded.interfaces_json', (role_id, *(encode(value) for value in values)))
            Store.emit(db, 'role.configured', payload={'role_id': role_id, 'declarations_only': True})
        return self.get_role(role_id)

    def replace_model(self, agent_id, model, *, runtime=None, capabilities=None):
        model = text(model, 'model')
        with self.store.transaction() as db:
            agent = self.get_agent(agent_id)
            if db.execute("SELECT 1 FROM executions WHERE agent_id=? AND (status='running' OR cleanup IN ('active','unknown'))", (agent_id,)).fetchone():
                raise ValueError('先停止当前执行并清理资源再替换模型')
            selected = agent.capabilities if capabilities is None else texts(capabilities, 'capabilities')
            appointment = db.execute("SELECT role_id FROM appointments WHERE agent_id=? AND status IN ('active','switching') AND expires_at>?", (agent_id, self.clock())).fetchone()
            if appointment and not set(self.get_role(appointment[0]).requirements) <= set(selected):
                raise ValueError('替换后的能力不满足当前角色')
            db.execute('UPDATE agents SET model=?,runtime=?,capabilities_json=? WHERE id=?', (model, text(runtime, 'runtime') if runtime else agent.runtime, encode(selected), agent_id))
            Store.emit(db, 'agent.model_replaced', workspace_id=agent.workspace_id, payload={'agent_id': agent_id, 'requested_model': model, 'served_model': None})
        return self.get_agent(agent_id)

    def cancel_task(self, task_id, *, reason='人类取消'):
        reason = text(reason, '取消原因')
        with self.store.transaction() as db:
            task = self.tasks.get(task_id)
            if task.owner_role_id is None or task.status in {'done','succeeded','cancelled'}:
                raise ValueError('非角色任务或任务已终结')
            executions = db.execute("SELECT id,agent_id FROM executions WHERE task_id=? AND status='running'", (task_id,)).fetchall()
            # 内部执行者可先于 Runtime 登记；取消不代表这些资源已经退出。
            db.execute("UPDATE executions SET cleanup='unknown' WHERE task_id=? AND status='running' AND EXISTS (SELECT 1 FROM internal_executors i WHERE i.execution_id=executions.id AND i.status='active')", (task_id,))
            db.execute("UPDATE executions SET status='cancelled',updated_at=? WHERE task_id=? AND status='running'", (self.clock(), task_id))
            db.execute("UPDATE tasks SET status='cancelled',updated_at=? WHERE id=?", (self.clock(), task_id))
            for execution in executions:
                db.execute("UPDATE agents SET work_status='idle' WHERE id=?", (execution['agent_id'],))
            Store.emit(db, 'task.cancelled', workspace_id=task.workspace_id, task_id=task_id, payload={'reason': reason})
        for execution in executions:
            self._cleanup_pending(execution['agent_id'])
        return self.tasks.get(task_id)

    def reassign_task(self, task_id, role_id):
        with self.store.transaction() as db:
            task = self.tasks.get(task_id)
            if task.owner_role_id is None or task.status in {'done','succeeded','cancelled'}:
                raise ValueError('只有未完成角色任务可以重新分配')
            previous, target = self.get_role(task.owner_role_id), self.get_role(role_id)
            if previous.organization_id != target.organization_id or target.status != 'active':
                raise ValueError('新角色必须是同组织中的有效角色')
            if db.execute("SELECT 1 FROM executions WHERE task_id=? AND (status='running' OR cleanup IN ('active','unknown'))", (task_id,)).fetchone():
                raise ValueError('先停止旧执行并确认资源清理，再重新分配')
            db.execute('UPDATE role_tasks SET role_id=? WHERE task_id=?', (role_id, task_id))
            db.execute('UPDATE directives SET role_id=? WHERE task_id=?', (role_id, task_id))
            db.execute('UPDATE directive_targets SET role_id=? WHERE task_id=?', (role_id, task_id))
            db.execute('UPDATE organization_messages SET role_id=? WHERE task_id=?', (role_id, task_id))
            Store.emit(db, 'task.reassigned', workspace_id=task.workspace_id, task_id=task_id, payload={'previous_role_id': previous.id, 'role_id': role_id})
        return self.tasks.get(task_id)

    def requeue(self, task_id, *, reason):
        reason = text(reason, '恢复原因')
        with self.store.transaction() as db:
            task = self.tasks.get(task_id)
            if task.owner_role_id is None or task.status not in {'blocked', 'interrupted', 'failed', 'cancelled'}:
                raise ValueError('只有受阻、中断、失败或取消的角色任务可显式恢复')
            role = self.get_role(task.owner_role_id)
            self._active_org(role.organization_id)
            if role.status != 'active':
                raise ValueError('角色已归档，不能通过恢复任务隐式复活职责')
            if db.execute("SELECT 1 FROM executions WHERE task_id=? AND (status='running' OR cleanup IN ('active','unknown'))", (task_id,)).fetchone():
                raise ValueError('原执行尚未清理，不得重放')
            if db.execute("SELECT 1 FROM execution_effects WHERE task_id=? AND status='unknown'", (task_id,)).fetchone():
                # 可以接管查询实际状态，但不能自动重执行操作；claim会保留effects与checkpoint。
                next_status = 'interrupted'
            else:
                next_status = 'pending'
            db.execute('UPDATE tasks SET status=?,updated_at=? WHERE id=?', (next_status, self.clock(), task_id))
            self._refresh(db, task.owner_role_id, workspace_id=task.workspace_id)
            Store.emit(db, 'task.requeued', workspace_id=task.workspace_id, task_id=task_id, payload={'reason': reason, 'automatic_replay': False})
        return self.tasks.get(task_id)

    def confirm_cleanup(self, execution_id, *, owner_stopped, evidence):
        if owner_stopped is not True or not isinstance(evidence, dict) or not evidence:
            raise ValueError('须由可信宿主明确确认原执行者已停止，并提供资源核实证据')
        with self.store.transaction() as db:
            execution = self.get_execution(execution_id)
            if execution.status == 'running':
                raise ValueError('先撤销有效执行/任职，不可只用声明清理活跃执行')
            db.execute("UPDATE executions SET cleanup='confirmed',updated_at=? WHERE id=?", (self.clock(), execution_id))
            db.execute("UPDATE internal_executors SET status='terminated' WHERE execution_id=? AND status='active'", (execution_id,))
            if execution.run_id:
                run = self.tasks.get_run(execution.run_id)
                if run.status in {'pending', 'running'}:
                    result = run.result | {'organization_cleanup': 'confirmed', 'owner_stopped': True, 'evidence': evidence, 'outcome': 'unknown'}
                    self.tasks._finish_run(db, run.id, "unknown", result, run.process_exit_code, run.session_id)
            Store.emit(db, 'execution.cleanup_confirmed', task_id=execution.task_id, payload={'execution_id': execution_id, 'evidence': evidence, 'authority': 'caller_attestation'})
        return self.get_execution(execution_id)

    def write_file(self, execution_id, token, path, content, *, expected_content=None, expected_version=0):
        """受控文件 CAS；原生 Shell 不经过此接口时仍须 Runtime 隔离。"""
        import os
        from pathlib import Path
        import tempfile
        if not isinstance(content, str) or (expected_content is not None and not isinstance(expected_content, str)) or type(expected_version) is not int or expected_version < 0:
            raise ValueError('文件内容与期望版本无效')
        resource = text(path, 'path')
        with self.store.transaction() as db:
            execution = self._execution(execution_id, token)
            if self.get_agent(execution.agent_id).runtime == 'orchestra':
                raise PermissionError('Orchestra Super 只能通过 dispatch_sub 交付叶子，不能直接写入父任务文件')
            task = self.tasks.get(execution.task_id)
            root = Path(db.execute('SELECT root FROM workspaces WHERE id=?', (task.workspace_id,)).fetchone()[0]).resolve()
            target = (root / resource).resolve()
            if not target.is_relative_to(root) or target == root or (root / resource).is_symlink():
                raise PermissionError('文件路径须位于当前工作空间，不能写符号链接')
            resource = target.relative_to(root).as_posix()
            row = db.execute('SELECT version FROM resource_writes WHERE workspace_id=? AND resource=?', (task.workspace_id, resource)).fetchone()
            version = row[0] if row else 0
            if version != expected_version:
                raise ValueError('文件版本冲突，必须重新读取并合并')
            actual = target.read_text() if target.exists() else None
            if actual != expected_content:
                raise ValueError('实际文件内容已变化或已有用户文件，拒绝覆盖')
            if not target.parent.is_dir():
                raise ValueError('目标父目录不存在；平台不隐式建立目录树')
            temporary = None
            try:
                fd, temporary = tempfile.mkstemp(prefix='.praxismesh-write-', dir=target.parent)
                with os.fdopen(fd, 'w') as stream:
                    stream.write(content)
                    stream.flush()
                    os.fsync(stream.fileno())
                # SQLite 事务不锁外部编辑器；慢写期间的新修改不能被旧快照覆盖。
                if target.is_symlink():
                    raise PermissionError('目标文件已变为符号链接，拒绝覆盖')
                actual = target.read_text() if target.exists() else None
                if actual != expected_content:
                    raise ValueError('实际文件内容已变化或已有用户文件，拒绝覆盖')
                if target.exists():
                    os.chmod(temporary, target.stat().st_mode & 0o777)
                # 临时文件同步可能跨过租约到期；发布前重新检查写入端代次。
                self._execution(execution_id, token)
                os.replace(temporary, target)
                temporary = None
                db.execute('INSERT INTO resource_writes VALUES(?,?,?,?,?) ON CONFLICT(workspace_id,resource) DO UPDATE SET version=excluded.version,content=excluded.content,execution_id=excluded.execution_id', (task.workspace_id, resource, version + 1, content, execution_id))
                Store.emit(db, 'resource.written', workspace_id=task.workspace_id, task_id=task.id, payload={'execution_id': execution_id, 'path': resource, 'version': version + 1})
            finally:
                if temporary is not None:
                    os.unlink(temporary)
        return {'path': resource, 'version': version + 1, 'content': content}

    def snapshot(self, org_id):
        """在同一读视图组装组织事实；不刷新队列、不提交调用方已有事务。"""
        from contextlib import nullcontext

        transaction = (nullcontext(self.store.connection) if self.store.connection.in_transaction
                       else self.store.transaction(immediate=False))
        with transaction:
            organization = self.get(org_id)
            roles, agents = self.roles(org_id), self.agents(org_id)
            appointments = [asdict(self.get_appointment(row[0])) for row in self.store.connection.execute(
                'SELECT a.id FROM appointments a JOIN roles r ON r.id=a.role_id WHERE r.organization_id=? ORDER BY a.id',
                (org_id,),
            )]
            return {
                'organization': asdict(organization),
                'roles': [asdict(role) for role in roles],
                'agents': [asdict(agent) for agent in agents],
                'appointments': appointments,
                'tasks': [task for role in roles for task in self.queue(role.id, refresh=False)],
                'messages': [asdict(message) for role in roles for message in self.inbox(role.id)],
                'memories': [dict(row) for row in self.store.connection.execute(
                    "SELECT * FROM organization_memories WHERE organization_id=? AND scope IN ('organization','role') AND valid=1 ORDER BY created_at,id",
                    (org_id,),
                )],
                'directives': [self.get_directive(row[0]) for row in self.store.connection.execute(
                    'SELECT id FROM directives WHERE organization_id=? ORDER BY created_at,id', (org_id,),
                )],
            }
