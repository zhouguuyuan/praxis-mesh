"""实际跨职责 Task/Message/Events 链路，不运行模型或共享来源私有上下文。"""
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform


@pytest.fixture
def setup(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project, kind='persistent')
        org = service.create('协作组织', workspace_id=workspace.id)
        source = service.create_role(org.id, '开发')
        target = service.create_role(org.id, '专业研究')
        task = service.create_task(source.id, workspace.id, '来源私有目标', ['交付'], context='来源私有上下文', constraints=['来源私有约束'])
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, source.id)
        execution = service.claim(lease.id, lease.token, task.id)
        service.checkpoint(execution.id, lease.token, {'private': '来源私有检查点'})
        collaboration = OrganizationCollaboration(service)
        yield platform, service, workspace, org, source, target, task, lease, execution, collaboration


def request(setup, **options):
    _, _, _, _, _, target, _, lease, execution, collaboration = setup
    return collaboration.request(execution.id, lease.token, target.id, '仅分享这个专业问题', 'question-1', **options)


def answer(setup, result):
    platform, service, workspace, _, _, target, _, _, _, _ = setup
    selected = platform.organization_lifecycle.start(
        platform.workspaces.get(workspace.id).root, 'manual', human_task_id=result['target_task_id'])
    assert selected.appointment.role_id == target.id and selected.reason == 'claimed'
    reply = service.reply(selected.execution.id, selected.appointment.token, result['message_id'], '实际回复：依据 experiment-1，证据仍不足。')
    return reply, selected.execution, selected.appointment


def test_vacant_target_has_consumable_task_with_explicit_content_only(setup):
    platform, service, _, _, source, target, task, _, _, _ = setup
    result = request(setup)
    assert result['status'] == 'requested' and result['replies'] == []
    assert result['data_only'] is True and result['native_permissions_changed'] is False
    target_task = platform.tasks.get(result['target_task_id'])
    assert target_task.owner_role_id == target.id and target_task.status == 'ready'
    assert target_task.slice_id != task.slice_id
    assert target_task.goal == '仅分享这个专业问题'
    encoded = json.dumps({'task': target_task.__dict__, 'inbox': [message.__dict__ for message in service.inbox(target.id, target_task.slice_id)]}, ensure_ascii=False)
    assert '来源私有' not in encoded
    assert service.inbox(target.id) == []
    assert service.inbox(source.id, task.slice_id) == []
    assert service.agents(target.organization_id)[0].id == service.get_appointment(setup[7].id).agent_id
    assert len(service.agents(target.organization_id)) == 1
    assert platform.tasks.get(task.id).owner_role_id == source.id
    assert platform.tasks.get(task.id).status == 'running'
    assert platform.tasks.runs(target_task.id) == []


def test_actual_reply_not_task_done_becomes_answer(setup):
    platform, service, _, _, _, _, _, lease, execution, collaboration = setup
    result = request(setup)
    target_task = platform.tasks.get(result['target_task_id'])
    agent = service.register(setup[3].id, setup[2].id, 'manual')
    target_lease = service.acquire(agent.id, setup[5].id)
    target_execution = service.claim(target_lease.id, target_lease.token, target_task.id)
    service.finish(target_execution.id, target_lease.token, 'done', {target_task.acceptance[0]: '只是调用方声明，未发送回复'})
    pending = collaboration.result(execution.id, lease.token, 'question-1')
    assert pending['target_task_status'] == 'done' and pending['status'] == 'requested'
    assert pending['replies'] == []


def test_reply_and_request_survive_restart_and_source_takeover(setup):
    platform, service, workspace, org, source, target, task, lease, execution, _ = setup
    result = request(setup)
    reply, _, _ = answer(setup, result)
    service.release(lease.id, lease.token)
    with Platform(platform.store.home) as reopened:
        successor = reopened.organization.register(org.id, workspace.id, 'manual')
        appointment = reopened.organization.acquire(successor.id, source.id)
        resumed = reopened.organization.claim(appointment.id, appointment.token, task.id)
        collaboration = OrganizationCollaboration(reopened.organization)
        answered = collaboration.result(resumed.id, appointment.token, 'question-1')
        assert answered['status'] == 'answered'
        assert answered['replies'][0]['id'] == reply.id
        assert answered['replies'][0]['sender'] == reply.sender
        assert answered['replies'][0]['reply_to'] == result['message_id']
        assert answered['replies'][0]['content'] == reply.content
        repeated = collaboration.request(resumed.id, appointment.token, target.id, '仅分享这个专业问题', 'question-1')
        assert repeated['target_task_id'] == result['target_task_id']
        assert len(reopened.organization.queue(target.id)) == 1
        with pytest.raises(PermissionError):
            collaboration.result(execution.id, lease.token, 'question-1')


@pytest.mark.parametrize('change', ['target', 'content', 'mode'])
def test_request_id_conflicting_payload_rejected_without_duplicate_work(setup, change):
    _, service, _, org, _, target, _, lease, execution, collaboration = setup
    result = request(setup)
    role = service.create_role(org.id, '另一专业') if change == 'target' else target
    with pytest.raises(ValueError, match='request_id'):
        collaboration.request(execution.id, lease.token, role.id,
                              '另一个问题' if change == 'content' else '仅分享这个专业问题',
                              'question-1', mode='collaboration' if change == 'mode' else 'assistance')
    repeated = request(setup)
    assert repeated['target_task_id'] == result['target_task_id']
    assert len(service.queue(target.id)) == 1


def test_stale_source_cannot_create_or_read_requests(setup):
    platform, service, _, _, _, target, _, lease, execution, collaboration = setup
    request(setup)
    service.revoke(lease.id)
    with pytest.raises(PermissionError):
        collaboration.request(execution.id, lease.token, target.id, '不能写', 'new')
    with pytest.raises(PermissionError):
        collaboration.result(execution.id, lease.token, 'question-1')
    assert len(service.queue(target.id)) == 1
    assert platform.store.connection.execute("SELECT count(*) FROM events WHERE kind='organization.requested'").fetchone()[0] == 1


def test_cross_organization_self_and_archived_targets_rejected(setup):
    _, service, _, _, source, target, _, lease, execution, collaboration = setup
    other = service.create('外部组织')
    foreign = service.create_role(other.id, '外部职责')
    service.archive_role(target.id)
    for role in (foreign, source, target):
        with pytest.raises(ValueError):
            collaboration.request(execution.id, lease.token, role.id, '不得投递', 'invalid')
    assert service.queue(target.id) == []


def test_result_does_not_read_other_source_task_or_unrelated_replies(setup):
    _, service, workspace, _, source, target, task, lease, execution, collaboration = setup
    result = request(setup)
    reply, _, _ = answer(setup, result)
    other_task = service.create_task(source.id, workspace.id, '另一个来源任务', ['交付'])
    service.finish(execution.id, lease.token, 'blocked')
    other_execution = service.claim(lease.id, lease.token, other_task.id)
    with pytest.raises(ValueError, match='当前来源任务'):
        collaboration.result(other_execution.id, lease.token, 'question-1')
    # 同一个请求键在不同来源 Task 下独立，不能读出第一任务的专业回复。
    second = collaboration.request(other_execution.id, lease.token, target.id, '仅分享这个专业问题', 'question-1')
    assert second['message_id'] != result['message_id'] and second['replies'] == []
    assert reply.id not in json.dumps(second)
    assert service.tasks.get(task.id).owner_role_id == source.id


def test_concurrent_same_request_creates_one_target_task(setup):
    platform, service, _, _, _, target, _, lease, execution, _ = setup
    barrier = threading.Barrier(2)

    def submit():
        with Platform(platform.store.home) as independent:
            barrier.wait(timeout=10)
            return OrganizationCollaboration(independent.organization).request(
                execution.id, lease.token, target.id, '并发显式问题', 'concurrent')

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: submit(), range(2)))
    assert results[0]['message_id'] == results[1]['message_id']
    assert results[0]['target_task_id'] == results[1]['target_task_id']
    assert len(service.queue(target.id)) == 1


def test_target_role_transfer_preserves_request_and_real_replies(setup):
    _, service, workspace, org, _, target, _, lease, execution, collaboration = setup
    result = request(setup)
    successor = service.create_role(org.id, '继任专业职责')
    setup[0].organization_evolution.transfer(target.id, successor.id)
    specialist = service.register(org.id, workspace.id, 'manual')
    target_lease = service.acquire(specialist.id, successor.id)
    target_execution = service.claim(target_lease.id, target_lease.token, result['target_task_id'])
    reply = service.reply(target_execution.id, target_lease.token, result['message_id'], '职责迁移后的实际回复')
    current = collaboration.result(execution.id, lease.token, 'question-1')
    assert current['target_role_id'] == successor.id and current['status'] == 'answered'
    assert current['replies'][0]['id'] == reply.id
    repeated = request(setup)
    assert repeated['target_task_id'] == result['target_task_id']
    assert repeated['target_role_id'] == successor.id


def test_database_error_rolls_back_task_and_message(setup):
    platform, service, _, _, _, target, _, _, _, _ = setup
    platform.store.connection.execute("CREATE TEMP TRIGGER reject_request BEFORE INSERT ON events "
                                      "WHEN NEW.kind='organization.requested' BEGIN SELECT RAISE(ABORT,'fixture failure'); END")
    with pytest.raises(sqlite3.IntegrityError, match='fixture failure'):
        request(setup)
    assert service.queue(target.id) == []
    assert platform.store.connection.execute('SELECT count(*) FROM organization_messages').fetchone()[0] == 0
