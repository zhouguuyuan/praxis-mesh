"""默认组织 Task 到同步程序的真实 SQLite/文件消费；不调用模型。"""
import time

import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path):
    root = tmp_path / 'project'
    root.mkdir()

    def no_model(*args, **kwargs):
        raise AssertionError('确定性程序不能启动模型 Runtime')

    with Platform(tmp_path / 'state', runtime_factory=no_model) as platform:
        workspace = platform.workspaces.attach(root)
        task = platform.create_task(workspace.id, '交付实际文件', acceptance=['实际文件已核验'])
        role = platform.organization.get_role(task.owner_role_id)
        agent = platform.organization.register(role.organization_id, workspace.id, 'python')
        appointment = platform.organization.acquire(agent.id, role.id)
        execution = platform.organization.claim(appointment.id, appointment.token, task.id)
        yield platform, workspace, root, task, agent, appointment, execution


def test_default_role_task_program_persists_real_artifact_and_needs_evidence(scope):
    platform, workspace, root, task, agent, appointment, execution = scope
    calls = []

    def callback():
        calls.append(1)
        platform.organization.write_file(execution.id, appointment.token, 'artifact.txt', '真实同步工件\n')
        return {'artifact': str(root / 'artifact.txt')}

    run = platform.program(task.id, 'produce_artifact', callback,
                           execution_id=execution.id, token=appointment.token)
    assert calls == [1] and run.status == 'succeeded'
    assert run.process_exit_code is None and run.result['process_exit_code'] is None
    assert run.result['cleanup_scope'] == 'synchronous_callback'
    assert run.result['organization_cleanup'] == 'confirmed'
    current = platform.organization.get_execution(execution.id)
    assert current.run_id == run.id and current.status == 'running' and current.cleanup == 'confirmed'
    assert current.checkpoint['program_result']['run_id'] == run.id
    assert platform.tasks.get(task.id).status == 'awaiting_acceptance'
    assert len(platform.organization.snapshot(role_org(platform, task))['agents']) == 1
    assert platform.organization.get_agent(agent.id).work_status == 'waiting'
    assert root.joinpath('artifact.txt').read_text() == '真实同步工件\n'
    with Platform(platform.store.home) as reopened:
        assert reopened.tasks.get_run(run.id).result['output']['artifact'] == str(root / 'artifact.txt')
        assert reopened.tasks.get(task.id).status == 'awaiting_acceptance'
        result = reopened.complete_task(task.id, {'实际文件已核验': root.joinpath('artifact.txt').read_text()})
        assert result.status == 'done'
    assert 'program.completed' in {event['kind'] for event in platform.events(workspace.id, task_id=task.id)}


def role_org(platform, task):
    return platform.organization.get_role(task.owner_role_id).organization_id


def test_runtime_factory_failure_finishes_unstarted_execution(scope):
    platform, _, _, task, _, appointment, execution = scope
    platform._runtime_factory = lambda *args, **kwargs: (_ for _ in ()).throw(RuntimeError('factory failed'))

    with pytest.raises(RuntimeError, match='factory failed'):
        platform.run(task.id, 'python', execution_id=execution.id, token=appointment.token)

    current = platform.organization.get_execution(execution.id)
    assert current.status == 'blocked' and current.cleanup == 'not_started'
    assert platform.tasks.get(task.id).status == 'blocked'
    assert platform.tasks.runs(task.id) == []


@pytest.mark.parametrize('identity', ['missing', 'stale', 'wrong_task'])
def test_invalid_authority_never_calls_program_or_creates_run(scope, identity):
    platform, workspace, _, task, _, appointment, execution = scope
    target = task
    options = {'execution_id': execution.id, 'token': appointment.token}
    if identity == 'missing':
        options = {}
    elif identity == 'stale':
        options['token'] += 1
    else:
        target = platform.create_task(workspace.id, '另一任务', acceptance=['另一任务事实'])
    calls = []
    with pytest.raises(PermissionError):
        platform.program(target.id, 'must_not_start', lambda: calls.append(1) or {}, **options)
    assert calls == [] and platform.tasks.runs(target.id) == []
    assert platform.organization.get_execution(execution.id).run_id is None
    assert len(platform.organization.snapshot(role_org(platform, task))['agents']) == 1


@pytest.mark.parametrize('failure', ['exception', 'invalid_output'])
def test_failed_callback_preserves_effects_and_is_not_replayed(scope, failure):
    platform, _, root, task, _, appointment, execution = scope
    calls = []

    def callback():
        calls.append(1)
        platform.organization.write_file(execution.id, appointment.token, 'partial.txt', '已写入，尚未验收')
        if failure == 'exception':
            raise RuntimeError('同步调用实际失败')
        return '非结构化事实'

    with pytest.raises((RuntimeError, ValueError)):
        platform.program(task.id, 'partial', callback, execution_id=execution.id, token=appointment.token)
    run = platform.tasks.runs(task.id)[0]
    assert run.status == 'failed' and run.result['partial_effects'] == 'unknown'
    assert run.process_exit_code is None and run.result['organization_cleanup'] == 'confirmed'
    assert platform.organization.get_execution(execution.id).status == 'failed'
    assert platform.tasks.get(task.id).status == 'failed'
    assert root.joinpath('partial.txt').read_text() == '已写入，尚未验收'
    with pytest.raises(PermissionError):
        platform.program(task.id, 'partial', callback, execution_id=execution.id, token=appointment.token)
    assert calls == [1] and len(platform.tasks.runs(task.id)) == 1
    with pytest.raises(ValueError):
        platform.complete_task(task.id, {'实际文件已核验': '失败不是交付'})


def test_revocation_during_callback_keeps_artifact_but_fences_late_success(scope):
    platform, workspace, root, task, _, appointment, execution = scope

    def callback():
        platform.organization.write_file(execution.id, appointment.token, 'before.txt', '撤任前真实成果')
        platform.organization.revoke(appointment.id)
        with pytest.raises(PermissionError):
            platform.organization.write_file(execution.id, appointment.token, 'after.txt', '不应落盘')
        return {'artifact': str(root / 'before.txt')}

    with pytest.raises(PermissionError):
        platform.program(task.id, 'revoked', callback, execution_id=execution.id, token=appointment.token)
    run = platform.tasks.runs(task.id)[0]
    assert run.status == 'unknown' and run.result['authority_lost'] is True
    assert run.result['output']['artifact'] == str(root / 'before.txt')
    assert run.result['organization_cleanup'] == 'confirmed'
    assert platform.organization.get_execution(execution.id).status == 'interrupted'
    assert platform.tasks.get(task.id).status == 'interrupted'
    assert root.joinpath('before.txt').read_text() == '撤任前真实成果'
    assert not root.joinpath('after.txt').exists()
    assert 'program.completed' not in {event['kind'] for event in platform.events(workspace.id, task_id=task.id)}
    with pytest.raises(ValueError):
        platform.complete_task(task.id, {'实际文件已核验': '撤任后的迟到回执不能验收'})


def test_registered_unfinished_internal_work_is_not_assumed_cleaned(scope):
    platform, _, _, task, _, appointment, execution = scope

    def callback():
        # 仅验证宿主已登记的未结束记录会阻止清理确认，不冒充实际启动子进程。
        platform.organization.internal(execution.id, appointment.token, 'reported-background-work', kind='process')
        return {'sync_call_returned': True}

    run = platform.program(task.id, 'unfinished_internal', callback,
                           execution_id=execution.id, token=appointment.token)
    assert run.status == 'succeeded' and run.result['organization_cleanup'] == 'unknown'
    assert platform.organization.get_execution(execution.id).cleanup == 'unknown'
    with pytest.raises(ValueError):
        platform.complete_task(task.id, {'实际文件已核验': '内部工作尚未清理'})
    with pytest.raises(ValueError):
        platform.organization.finish(execution.id, appointment.token, 'done', {'实际文件已核验': '尚不可提交'})


def test_long_sync_callback_renews_actual_appointment(scope):
    platform, _, _, task, agent, appointment, execution = scope
    shortened = platform.organization.heartbeat(appointment.id, appointment.token, ttl=0.15)

    def callback():
        time.sleep(0.5)
        current = platform.organization.get_appointment(appointment.id)
        assert current.expires_at > shortened.expires_at
        assert current.expires_at > time.time()
        return {'lease_renewed': True}

    run = platform.program(task.id, 'renew_lease', callback,
                           execution_id=execution.id, token=appointment.token)
    assert run.status == 'succeeded'
    assert platform.organization.get_agent(agent.id).lifecycle == 'alive'
    assert platform.tasks.get(task.id).status == 'awaiting_acceptance'
