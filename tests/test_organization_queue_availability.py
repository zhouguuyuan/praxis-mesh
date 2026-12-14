"""Automatic claiming skips unsafe takeover candidates; Task locks are not Role/resource locks."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def queue(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Queue availability', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Delivery')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, role.id)
        work = service.create_task(role.id, workspace.id, 'Old resources not stopped', ('Verifiable result',), priority=100)
        execution = service.claim(lease.id, lease.token, work.id)
        service.checkpoint(execution.id, lease.token, {'artifacts': ['old-result.txt']})
        child = service.internal(execution.id, lease.token, 'old-native-child')
        service.release(lease.id, lease.token)
        successor = service.register(org.id, workspace.id, 'manual')
        appointment = service.acquire(successor.id, role.id)
        yield platform, service, workspace, org, role, work, execution, child, appointment


def test_default_claim_skips_only_task_with_unconfirmed_old_resources(queue):
    platform, service, workspace, _org, role, old_task, old_execution, child, lease = queue
    ready = service.create_task(role.id, workspace.id, 'Independent executable work', ('Verifiable result',))
    selected = service.claim(lease.id, lease.token)
    assert selected.task_id == ready.id
    assert service.get_execution(old_execution.id).cleanup == 'unknown'
    assert platform.tasks.get(old_task.id).status == 'interrupted'
    assert service._row('internal_executors', child['id'])['status'] == 'active'
    assert platform.tasks.runs(ready.id) == []


def test_no_available_task_returns_idle_without_creating_an_execution(queue):
    platform, service, _workspace, _org, _role, task, old_execution, _child, lease = queue
    assert service.claim(lease.id, lease.token) is None
    assert [item.id for item in service.executions(task_id=task.id)] == [old_execution.id]
    assert platform.tasks.get(task.id).status == 'interrupted'
    assert service.get_agent(lease.agent_id).work_status == 'idle'


def test_explicit_unsafe_takeover_still_rejects_then_restores_checkpoint(queue):
    _platform, service, _workspace, _org, _role, task, old_execution, child, lease = queue
    with pytest.raises(ValueError, match='old resources remain uncleaned'):
        service.claim(lease.id, lease.token, task.id)
    service.confirm_cleanup(old_execution.id, owner_stopped=True,
                            evidence={'host': 'Test host verified prior resource exit'})
    selected = service.claim(lease.id, lease.token)
    assert selected.task_id == task.id
    assert selected.checkpoint == {'artifacts': ['old-result.txt']}
    assert service._row('internal_executors', child['id'])['status'] == 'terminated'


def test_unknown_external_effect_remains_available_for_investigation(queue):
    _platform, service, workspace, _org, role, _task, old_execution, _child, lease = queue
    available = service.create_task(role.id, workspace.id, 'Verify actual external action', ('Verifiable result',))
    execution = service.claim(lease.id, lease.token, available.id)
    service.prepare_effect(execution.id, lease.token, 'external-1', 'Verify only; never blindly replay')
    service.finish(execution.id, lease.token, 'interrupted')
    selected = service.claim(lease.id, lease.token)
    assert selected.task_id == available.id
    with pytest.raises(ValueError, match='unknown'):
        service.prepare_effect(selected.id, lease.token, 'external-1', 'No blind replay')
    assert service.get_execution(old_execution.id).cleanup == 'unknown'
