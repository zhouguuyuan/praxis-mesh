"""受 fencing 保护的组织请求；复用 Task/Message/Events，不创建第二套工作队列。"""
from __future__ import annotations

import json

from .core.store import Store, encode, new_id
from .tasks import text
from .patrol_policy import HEADED_SUPER

_ACCEPTANCE = '通过关联回复给出有来源的专业意见或明确说明证据不足'


class OrganizationCollaboration:
    def __init__(self, organization):
        self.organization = organization

    def _source(self, execution_id, token):
        service = self.organization
        execution = service._execution(execution_id, token)
        task = service.tasks.get(execution.task_id)
        appointment = service.get_appointment(execution.appointment_id)
        role = service.get_role(appointment.role_id)
        if task.owner_role_id != role.id:
            raise PermissionError('执行的任务归属与当前任职不一致')
        return execution, task, role

    @staticmethod
    def _key(request_id):
        request_id = text(request_id, 'request_id')
        if len(request_id) > 200:
            raise ValueError('request_id 最多200字符')
        return request_id

    @staticmethod
    def _reference(db, task, request_id):
        row = db.execute("SELECT payload_json FROM events WHERE workspace_id=? AND task_id=? "
                         "AND kind='organization.requested' AND json_extract(payload_json,'$.request_id')=? "
                         'ORDER BY seq LIMIT 1', (task.workspace_id, task.id, request_id)).fetchone()
        return json.loads(row[0]) if row else None

    def _response(self, db, source_task, source_role, reference):
        service = self.organization
        target = service.tasks.get(reference['target_task_id'])
        target_role = service.get_role(target.owner_role_id)
        message = service._message_row(reference['message_id'])
        if (target.workspace_id != source_task.workspace_id
                or target_role.organization_id != source_role.organization_id
                or message['organization_id'] != source_role.organization_id
                or message['role_id'] != target_role.id or message['task_id'] != target.id
                or message['slice_id'] != target.slice_id or message['kind'] != 'request'):
            raise PermissionError('组织请求的职责、任务或任务片关联已不一致')
        replies = [service._message_row(row['id']) for row in db.execute(
            "SELECT id FROM organization_messages WHERE reply_to=? "
            "AND organization_id=? AND role_id=? AND task_id=? AND slice_id=? AND kind='reply' ORDER BY created_at,id",
            (message['id'], source_role.organization_id, target_role.id, target.id, target.slice_id))]
        return {'request_id': reference['request_id'], 'source_task_id': source_task.id,
                'source_role_id': source_role.id, 'target_task_id': target.id, 'target_role_id': target_role.id,
                'message_id': message['id'], 'mode': message['mode'], 'content': message['content'],
                'status': 'answered' if replies else 'requested', 'target_task_status': target.status,
                'replies': replies, 'data_only': True, 'native_permissions_changed': False,
                'observed_at': service.clock()}

    def request(self, execution_id, token, target_role_id, content, request_id, *, mode='assistance'):
        request_id = self._key(request_id)
        content, target_role_id = text(content, 'content'), text(target_role_id, 'target_role_id')
        if len(content) > 64000 or mode not in {'assistance', 'collaboration'}:
            raise ValueError('请求内容最多64000字符，mode 须为 assistance 或 collaboration；稳定服务使用现有服务接口')
        service = self.organization
        with service.store.transaction() as db:
            execution, task, role = self._source(execution_id, token)
            reference = self._reference(db, task, request_id)
            if reference is not None:
                original = service._message_row(reference['message_id'])
                if (reference['original_target_role_id'], original['content'], original['mode']) != (target_role_id, content, mode):
                    raise ValueError('同一 request_id 不能复用不同目标、内容或协作模式')
                return self._response(db, task, role, reference)
            target_role = service.get_role(target_role_id)
            if target_role.organization_id != role.organization_id or target_role.status != 'active':
                raise ValueError('目标须为同组织中的有效 Role')
            if target_role.id == role.id:
                raise ValueError('本职责工作直接处理，不为自己创建跨角色请求')
            # 新任务仅包含显式请求及关联 ID，不复制来源目标、检查点、收件箱或私有上下文。
            target = service._create_task(
                db, target_role.id, task.workspace_id, content, (_ACCEPTANCE,),
                encode({'source_task_id': task.id, 'request_id': request_id, 'kind': 'organizational_request'}),
                ('仅处理显式请求；区分事实、判断与未知；不获得额外原生权限。',), 0, False, ())
            if (mode == 'collaboration' and service.patrol_factory and execution.run_id is None
                    and HEADED_SUPER in service.get_agent(execution.agent_id).capabilities):
                service.patrol_factory().enroll(task.id, [target.id])
            identity = new_id('message')
            db.execute("INSERT INTO organization_messages VALUES(?,?,?,?,?,'request',?,?,?,NULL,'unread',?)",
                       (identity, role.organization_id, target_role.id, target.id, execution.agent_id,
                        mode, content, target.slice_id, service.clock()))
            reference = {'request_id': request_id, 'target_task_id': target.id, 'message_id': identity,
                         'original_target_role_id': target_role.id, 'source_execution_id': execution.id}
            Store.emit(db, 'organization.requested', workspace_id=task.workspace_id,
                       task_id=task.id, payload=reference)
            return self._response(db, task, role, reference)

    def result(self, execution_id, token, request_id):
        request_id = self._key(request_id)
        service = self.organization
        with service.store.transaction() as db:
            _, task, role = self._source(execution_id, token)
            reference = self._reference(db, task, request_id)
            if reference is None:
                raise ValueError('当前来源任务没有此组织请求')
            return self._response(db, task, role, reference)
