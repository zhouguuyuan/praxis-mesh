"""人类明确恢复已取消任务；消费实际 SDK、HTTP、CLI，不自动启动 Runtime。"""
import json

import pytest
from fastapi.testclient import TestClient

from praxismesh.cli import main
from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('人类恢复工作', workspace_id=workspace.id)
        role = service.create_role(org.id, '交付')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, '继续已有工作', ('结果可核实',))
        yield platform, service, workspace, org, role, agent, lease, task, project, home


def test_explicit_requeue_preserves_artifact_progress_and_old_execution_fencing(scope):
    platform, service, workspace, _org, role, _agent, lease, task, project, _home = scope
    original = service.claim(lease.id, lease.token, task.id)
    service.write_file(original.id, lease.token, 'partial.txt', '已完成的工作')
    checkpoint = {'artifacts': ['partial.txt'], 'remaining': ['核实交付']}
    service.checkpoint(original.id, lease.token, checkpoint)
    service.cancel_task(task.id, reason='人类临时停止')
    assert service.claim(lease.id, lease.token) is None

    restored = service.requeue(task.id, reason='人类明确继续，优先使用已有成果')
    assert restored.id == task.id and restored.owner_role_id == role.id
    assert restored.status == 'ready' and restored.progress == checkpoint
    assert platform.tasks.runs(task.id) == []
    resumed = service.claim(lease.id, lease.token, task.id)
    assert resumed.id != original.id and resumed.checkpoint == checkpoint
    assert (project / 'partial.txt').read_text() == '已完成的工作'
    with pytest.raises(PermissionError):
        service.checkpoint(original.id, lease.token, {'obsolete': True})
    records = [event for event in platform.events(workspace.id, task_id=task.id)
               if event['kind'] == 'task.requeued']
    assert records[-1]['payload']['automatic_replay'] is False
    assert records[-1]['payload']['reason'] == '人类明确继续，优先使用已有成果'


def test_explicit_requeue_still_requires_internal_resource_cleanup(scope):
    platform, service, _workspace, _org, _role, _agent, lease, task, _project, _home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.internal(execution.id, lease.token, 'native-child')
    service.cancel_task(task.id)
    with pytest.raises(ValueError, match='清理'):
        service.requeue(task.id, reason='不能绕过未停止的旧资源')
    assert platform.tasks.get(task.id).status == 'cancelled'
    service.confirm_cleanup(execution.id, owner_stopped=True, evidence={'host': '核实子资源已停止'})
    assert service.requeue(task.id, reason='已核实资源清理，明确恢复').status == 'ready'


def test_cancelled_external_effect_recovery_survives_restart_without_replay(scope):
    _platform, service, workspace, org, role, agent, lease, task, _project, home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.checkpoint(execution.id, lease.token, {'external_ref': 'publish-1'})
    service.prepare_effect(execution.id, lease.token, 'publish-1', '需核实的既有操作')
    service.cancel_task(task.id)
    service.close_agent(agent.id)
    with Platform(home) as restarted:
        restored = restarted.organization.requeue(task.id, reason='重启后先查实际外部状态')
        assert restored.status == 'interrupted'
        assert restarted.tasks.runs(task.id) == []
        successor = restarted.organization.register(org.id, workspace.id, 'manual')
        appointment = restarted.organization.acquire(successor.id, role.id)
        resumed = restarted.organization.claim(appointment.id, appointment.token, task.id)
        context = restarted.organization.build_context(resumed.id, appointment.token)
        assert context['recovery']['checkpoint'] == {'external_ref': 'publish-1'}
        assert context['recovery']['effects'][0]['status'] == 'unknown'
        with pytest.raises(ValueError, match='未知'):
            restarted.organization.prepare_effect(resumed.id, appointment.token, 'publish-1', '不可重放')
        with pytest.raises(ValueError, match='未知'):
            restarted.organization.finish(resumed.id, appointment.token, 'done', {'结果可核实': '还未核实'})
        restarted.organization.resolve_effect(resumed.id, appointment.token, 'publish-1', 'applied',
                                               {'remote_receipt': '测试模拟的实际查询结果'})
        assert restarted.organization.prepare_effect(resumed.id, appointment.token, 'publish-1',
                                                      '已执行，不再执行')['status'] == 'applied'


def test_cancelled_pending_task_keeps_dependency_contract(scope):
    _platform, service, workspace, _org, role, _agent, lease, task, _project, _home = scope
    dependent = service.create_task(role.id, workspace.id, '依赖后的工作', ('结果可核实',),
                                    dependencies=(task.id,))
    service.cancel_task(dependent.id)
    restored = service.requeue(dependent.id, reason='人类恢复等待依赖的工作')
    assert restored.status == 'pending'
    with pytest.raises(ValueError, match='依赖'):
        service.claim(lease.id, lease.token, dependent.id)
    execution = service.claim(lease.id, lease.token, task.id)
    service.finish(execution.id, lease.token, 'done', {'结果可核实': '调用方核实声明'})
    assert service.claim(lease.id, lease.token, dependent.id).task_id == dependent.id


def test_done_task_cannot_be_requeued_and_reason_is_required(scope):
    platform, service, workspace, _org, role, _agent, lease, task, _project, _home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.finish(execution.id, lease.token, 'done', {'结果可核实': '调用方核实声明'})
    with pytest.raises(ValueError, match='角色任务'):
        service.requeue(task.id, reason='禁止重放已完成任务')
    another = service.create_task(role.id, workspace.id, '待取消工作', ('结果可核实',))
    service.cancel_task(another.id)
    with pytest.raises(ValueError, match='恢复原因'):
        service.requeue(another.id, reason=' ')
    assert platform.tasks.get(another.id).status == 'cancelled'


@pytest.mark.parametrize('archive', ['role', 'organization'])
def test_requeue_does_not_revive_archived_responsibility(scope, archive):
    platform, service, _workspace, org, role, _agent, _lease, task, _project, _home = scope
    service.cancel_task(task.id)
    if archive == 'role':
        service.archive_role(role.id)
    else:
        platform.organization_evolution.archive(org.id)
    with pytest.raises(ValueError, match='归档'):
        service.requeue(task.id, reason='不能隐式复活已归档职责')
    assert platform.tasks.get(task.id).status == 'cancelled'


def test_workbench_http_cancel_then_explicit_requeue_uses_same_task(scope):
    platform, _service, _workspace, _org, role, _agent, _lease, task, _project, home = scope
    token = 'human-recovery-test-only'
    with TestClient(create_app(home, token=token), base_url='http://127.0.0.1',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        cancelled = client.post(f'/api/organization-tasks/{task.id}/cancel', json={'reason': '人工停止'})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()['status'] == 'cancelled'
        restored = client.post(f'/api/organization-tasks/{task.id}/requeue', json={'reason': '人工明确恢复'})
        assert restored.status_code == 200, restored.text
        assert restored.json()['id'] == task.id and restored.json()['status'] == 'ready'
        queue = client.get(f'/api/roles/{role.id}/tasks').json()['tasks']
        assert [item['id'] for item in queue] == [task.id]
    assert platform.tasks.runs(task.id) == []


def test_cli_cancel_then_explicit_requeue_reopens_durable_task(scope, capsys):
    platform, _service, _workspace, _org, _role, _agent, _lease, task, _project, home = scope
    command = ['--data-home', str(home), 'org', 'task']
    assert main([*command, 'cancel', task.id, '--reason', '人工停止']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'cancelled'
    code = main([*command, 'requeue', task.id, '--reason', '人工明确恢复'])
    result = capsys.readouterr()
    assert code == 0, result.err
    restored = json.loads(result.out)
    assert restored['id'] == task.id and restored['status'] == 'ready'
    assert platform.tasks.runs(task.id) == []
