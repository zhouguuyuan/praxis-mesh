"""Human-explicit canceled-task recovery through actual SDK/HTTP/CLI, without automatic Runtime launch."""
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
        org = service.create('Human-restored work', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Delivery')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, role.id)
        task = service.create_task(role.id, workspace.id, 'Continue existing work', ('Verifiable result',))
        yield platform, service, workspace, org, role, agent, lease, task, project, home


def test_explicit_requeue_preserves_artifact_progress_and_old_execution_fencing(scope):
    platform, service, workspace, _org, role, _agent, lease, task, project, _home = scope
    original = service.claim(lease.id, lease.token, task.id)
    service.write_file(original.id, lease.token, 'partial.txt', 'Completed work')
    checkpoint = {'artifacts': ['partial.txt'], 'remaining': ['Verify delivery']}
    service.checkpoint(original.id, lease.token, checkpoint)
    service.cancel_task(task.id, reason='Human temporary stop')
    assert service.claim(lease.id, lease.token) is None

    restored = service.requeue(task.id, reason='Human explicitly continues, prioritizing existing artifacts')
    assert restored.id == task.id and restored.owner_role_id == role.id
    assert restored.status == 'ready' and restored.progress == checkpoint
    assert platform.tasks.runs(task.id) == []
    resumed = service.claim(lease.id, lease.token, task.id)
    assert resumed.id != original.id and resumed.checkpoint == checkpoint
    assert (project / 'partial.txt').read_text() == 'Completed work'
    with pytest.raises(PermissionError):
        service.checkpoint(original.id, lease.token, {'obsolete': True})
    records = [event for event in platform.events(workspace.id, task_id=task.id)
               if event['kind'] == 'task.requeued']
    assert records[-1]['payload']['automatic_replay'] is False
    assert records[-1]['payload']['reason'] == 'Human explicitly continues, prioritizing existing artifacts'


def test_explicit_requeue_still_requires_internal_resource_cleanup(scope):
    platform, service, _workspace, _org, _role, _agent, lease, task, _project, _home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.internal(execution.id, lease.token, 'native-child')
    service.cancel_task(task.id)
    with pytest.raises(ValueError, match='not cleaned'):
        service.requeue(task.id, reason='Never bypass unstopped resources')
    assert platform.tasks.get(task.id).status == 'cancelled'
    service.confirm_cleanup(execution.id, owner_stopped=True, evidence={'host': 'Verify child resources stopped'})
    assert service.requeue(task.id, reason='Cleanup verified; explicitly recover').status == 'ready'


def test_cancelled_external_effect_recovery_survives_restart_without_replay(scope):
    _platform, service, workspace, org, role, agent, lease, task, _project, home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.checkpoint(execution.id, lease.token, {'external_ref': 'publish-1'})
    service.prepare_effect(execution.id, lease.token, 'publish-1', 'Existing action to verify')
    service.cancel_task(task.id)
    service.close_agent(agent.id)
    with Platform(home) as restarted:
        restored = restarted.organization.requeue(task.id, reason='Check actual external state after restart')
        assert restored.status == 'interrupted'
        assert restarted.tasks.runs(task.id) == []
        successor = restarted.organization.register(org.id, workspace.id, 'manual')
        appointment = restarted.organization.acquire(successor.id, role.id)
        resumed = restarted.organization.claim(appointment.id, appointment.token, task.id)
        context = restarted.organization.build_context(resumed.id, appointment.token)
        assert context['recovery']['checkpoint'] == {'external_ref': 'publish-1'}
        assert context['recovery']['effects'][0]['status'] == 'unknown'
        with pytest.raises(ValueError, match='unknown'):
            restarted.organization.prepare_effect(resumed.id, appointment.token, 'publish-1', 'replay prohibited')
        with pytest.raises(ValueError, match='unknown'):
            restarted.organization.finish(resumed.id, appointment.token, 'done', {'Verifiable result': 'Not yet verified'})
        restarted.organization.resolve_effect(resumed.id, appointment.token, 'publish-1', 'applied',
                                               {'remote_receipt': 'Actual query result simulated by test'})
        assert restarted.organization.prepare_effect(resumed.id, appointment.token, 'publish-1',
                                                      'Already executed; never repeat')['status'] == 'applied'


def test_cancelled_pending_task_keeps_dependency_contract(scope):
    _platform, service, workspace, _org, role, _agent, lease, task, _project, _home = scope
    dependent = service.create_task(role.id, workspace.id, 'Work after dependency', ('Verifiable result',),
                                    dependencies=(task.id,))
    service.cancel_task(dependent.id)
    restored = service.requeue(dependent.id, reason='Human restores dependency-waiting work')
    assert restored.status == 'pending'
    with pytest.raises(ValueError, match='dependencies are unmet'):
        service.claim(lease.id, lease.token, dependent.id)
    execution = service.claim(lease.id, lease.token, task.id)
    service.finish(execution.id, lease.token, 'done', {'Verifiable result': 'Caller verification attestation'})
    assert service.claim(lease.id, lease.token, dependent.id).task_id == dependent.id


def test_done_task_cannot_be_requeued_and_reason_is_required(scope):
    platform, service, workspace, _org, role, _agent, lease, task, _project, _home = scope
    execution = service.claim(lease.id, lease.token, task.id)
    service.finish(execution.id, lease.token, 'done', {'Verifiable result': 'Caller verification attestation'})
    with pytest.raises(ValueError, match='role tasks'):
        service.requeue(task.id, reason='Never replay completed tasks')
    another = service.create_task(role.id, workspace.id, 'Work pending cancellation', ('Verifiable result',))
    service.cancel_task(another.id)
    with pytest.raises(ValueError, match='Recovery reason'):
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
    with pytest.raises(ValueError, match='archived'):
        service.requeue(task.id, reason='Never implicitly revive archived responsibilities')
    assert platform.tasks.get(task.id).status == 'cancelled'


def test_workbench_http_cancel_then_explicit_requeue_uses_same_task(scope):
    platform, _service, _workspace, _org, role, _agent, _lease, task, _project, home = scope
    token = 'human-recovery-test-only'
    with TestClient(create_app(home, token=token), base_url='http://127.0.0.1',
                    headers={'Authorization': 'Bearer ' + token}) as client:
        cancelled = client.post(f'/api/organization-tasks/{task.id}/cancel', json={'reason': 'Human stop'})
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()['status'] == 'cancelled'
        restored = client.post(f'/api/organization-tasks/{task.id}/requeue', json={'reason': 'Explicit human recovery'})
        assert restored.status_code == 200, restored.text
        assert restored.json()['id'] == task.id and restored.json()['status'] == 'ready'
        queue = client.get(f'/api/roles/{role.id}/tasks').json()['tasks']
        assert [item['id'] for item in queue] == [task.id]
    assert platform.tasks.runs(task.id) == []


def test_cli_cancel_then_explicit_requeue_reopens_durable_task(scope, capsys):
    platform, _service, _workspace, _org, _role, _agent, _lease, task, _project, home = scope
    command = ['--data-home', str(home), 'org', 'task']
    assert main([*command, 'cancel', task.id, '--reason', 'Human stop']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'cancelled'
    code = main([*command, 'requeue', task.id, '--reason', 'Explicit human recovery'])
    result = capsys.readouterr()
    assert code == 0, result.err
    restored = json.loads(result.out)
    assert restored['id'] == task.id and restored['status'] == 'ready'
    assert platform.tasks.runs(task.id) == []
