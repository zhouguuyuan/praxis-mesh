"""普通新任务可在认领前补充依赖；恢复旧任务不改变已执行契约。"""
import json
import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from praxismesh.cli import main
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        source = platform.create_task(workspace.id, '先交付公开结果', context='source-private',
                                      acceptance=('通过',))
        target = platform.create_task(workspace.id, '消费公开结果', acceptance=('通过',))
        role = platform.organization.get_role(target.owner_role_id)
        agent = platform.organization.register(role.organization_id, workspace.id, 'manual')
        lease = platform.organization.acquire(agent.id, role.id)
        yield platform, workspace, source, target, role, lease, home


def dependency_events(platform, workspace, task):
    return [event for event in platform.events(workspace.id, task_id=task.id)
            if event['kind'] == 'task.dependency_added']


@pytest.mark.parametrize('entry', ['sdk', 'cli'])
def test_default_ready_tasks_can_declare_dependencies_before_claim(scope, capsys, entry):
    platform, workspace, source, target, _role, lease, home = scope
    service = platform.organization
    assert target.status == source.status == 'ready'
    assert target.slice_id != source.slice_id
    expected = {'source_task_id': source.id, 'summary': '公开交付摘要',
                'instruction_priority': 'data_only'}
    if entry == 'sdk':
        assert platform.tasks.depend(target.id, source.id, '公开交付摘要') == expected
    else:
        assert main(['--data-home', str(home), 'task', 'depend', target.id,
                     source.id, '公开交付摘要']) == 0
        assert json.loads(capsys.readouterr().out) == expected
    assert platform.tasks.get(target.id).status == 'pending'
    events = dependency_events(platform, workspace, target)
    assert len(events) == 1 and events[0]['payload'] == expected
    assert 'source-private' not in json.dumps(events)
    with pytest.raises(ValueError, match='依赖'):
        service.claim(lease.id, lease.token, target.id)
    producer = service.claim(lease.id, lease.token, source.id)
    service.finish(producer.id, lease.token, 'done', {'通过': '纯内核测试的显式调用方验收'})
    assert next(item for item in service.queue(target.owner_role_id)
                if item['id'] == target.id)['status'] == 'ready'
    consumer = service.claim(lease.id, lease.token, target.id)
    service.finish(consumer.id, lease.token, 'done', {'通过': '纯内核测试的显式调用方验收'})

    # 已交付依赖不会让另一个新任务退回 Pending。
    later = platform.create_task(workspace.id, '复用已交付结果', acceptance=('通过',))
    platform.tasks.depend(later.id, source.id, '已交付的公开契约')
    assert platform.tasks.get(later.id).status == 'ready'
    assert service.claim(lease.id, lease.token, later.id).task_id == later.id
    with Platform(home) as reopened:
        assert reopened.tasks.dependencies(target.id) == [
            {'source_task_id': source.id, 'summary': '公开交付摘要', 'status': 'done'}]
        assert reopened.tasks.get(target.id).slice_id == target.slice_id
        assert reopened.tasks.runs(target.id) == []


@pytest.mark.parametrize('history', ['execution', 'legacy_run'])
def test_requeued_ready_task_cannot_rewrite_executed_dependency_contract(scope, history):
    platform, workspace, source, target, role, lease, _home = scope
    service = platform.organization
    if history == 'execution':
        execution = service.claim(lease.id, lease.token, target.id)
        service.checkpoint(execution.id, lease.token, {'kept': '原执行检查点'})
        service.cancel_task(target.id)
    else:
        # 原生 Run 历史可以先于显式角色迁移；此处仅登记失败记录，不启动进程。
        target = platform.tasks.create(workspace.id, '有旧运行历史的迁移任务', acceptance=('通过',))
        run = platform.tasks.create_run(target.id, 'record-only-fixture')
        platform.tasks.finish_run(run.id, 'failed', {'error': '测试中的已知失败记录'})
        service.adopt_task(target.id, role.id)
    restored = service.requeue(target.id, reason='保留旧工作明确恢复')
    assert restored.status == 'ready'
    with pytest.raises(ValueError, match='执行前'):
        platform.tasks.depend(target.id, source.id, '不得追改旧契约')
    assert platform.tasks.get(target.id) == restored
    assert platform.tasks.dependencies(target.id) == []
    assert dependency_events(platform, workspace, target) == []
    if history == 'execution':
        assert service.get_execution(execution.id).checkpoint == {'kept': '原执行检查点'}
    else:
        assert platform.tasks.get_run(run.id).status == 'failed'


@pytest.mark.parametrize('source_kind', ['foreign', 'legacy'])
def test_ready_dependency_entry_retains_organization_boundary(scope, source_kind):
    platform, workspace, _source, target, _role, _lease, _home = scope
    if source_kind == 'foreign':
        organization = platform.organization.create('共享环境中的其他组织', workspace_id=workspace.id)
        role = platform.organization.create_role(organization.id, '外组织职责')
        source = platform.organization.create_task(role.id, workspace.id, '不能越界', ('通过',))
    else:
        source = platform.tasks.create(workspace.id, '未显式迁移的任务', acceptance=('通过',))
    with pytest.raises(ValueError, match='同一组织'):
        platform.tasks.depend(target.id, source.id, '不能靠 Ready 绕过组织边界')
    assert platform.tasks.get(target.id).status == 'ready'
    assert platform.tasks.dependencies(target.id) == []
    assert dependency_events(platform, workspace, target) == []


def test_ready_dependency_cycle_rejection_does_not_change_state_or_emit_event(scope):
    platform, workspace, source, target, _role, _lease, _home = scope
    platform.tasks.depend(target.id, source.id, '源任务先交付')
    with pytest.raises(ValueError, match='循环'):
        platform.tasks.depend(source.id, target.id, '不能反向闭环')
    assert platform.tasks.get(source.id).status == 'ready'
    assert platform.tasks.get(target.id).status == 'pending'
    assert platform.tasks.dependencies(source.id) == []
    assert dependency_events(platform, workspace, source) == []


def test_dependency_and_claim_on_independent_connections_have_one_legal_winner(scope):
    platform, _workspace, source, target, _role, lease, home = scope
    barrier = threading.Barrier(2)

    def attempt(action):
        with Platform(home) as independent:
            barrier.wait(timeout=10)
            try:
                if action == 'depend':
                    independent.tasks.depend(target.id, source.id, '并发前置交付')
                else:
                    independent.organization.claim(lease.id, lease.token, target.id)
            except ValueError as error:
                return action, False, str(error)
            return action, True, ''

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = {action: (accepted, error) for action, accepted, error
                   in pool.map(attempt, ['depend', 'claim'])}
    assert sum(result[0] for result in results.values()) == 1, results
    dependencies = platform.tasks.dependencies(target.id)
    executions = list(platform.store.connection.execute(
        'SELECT id FROM executions WHERE task_id=?', (target.id,)))
    if results['depend'][0]:
        assert platform.tasks.get(target.id).status == 'pending'
        assert len(dependencies) == 1 and executions == []
        assert '依赖' in results['claim'][1]
    else:
        assert platform.tasks.get(target.id).status == 'running'
        assert dependencies == [] and len(executions) == 1
        assert '执行前' in results['depend'][1]
