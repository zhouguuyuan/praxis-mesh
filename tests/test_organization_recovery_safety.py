"""Actual persisted recovery/cancellation, without external models/business actions."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def work(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'data') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        organization = service.create('Recovery boundaries', workspace_id=workspace.id)
        role = service.create_role(organization.id, 'Delivery')
        agent = service.register(organization.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, role.id)
        yield platform, service, workspace, organization, role, agent, appointment


def test_cancel_keeps_internal_cleanup_unknown_until_host_confirmation(work):
    platform, service, workspace, organization, role, agent, appointment = work
    task = service.create_task(role.id, workspace.id, 'Includes internal workers', ('Delivery',))
    execution = service.claim(appointment.id, appointment.token, task.id)
    internal = service.internal(execution.id, appointment.token, 'native-child')
    target = service.create_role(organization.id, 'Successor responsibility')

    service.cancel_task(task.id)
    assert service.get_execution(execution.id).cleanup == 'unknown'
    assert service._row('internal_executors', internal['id'])['status'] == 'active'
    pending = service.switch(agent.id, target.id)
    assert pending.status == 'switching'
    with pytest.raises(PermissionError):
        service.claim(pending.id, pending.token)

    service.confirm_cleanup(execution.id, owner_stopped=True,
                            evidence={'host': 'Internal worker stop verified'})
    assert service.switch(agent.id, target.id).status == 'active'
    assert service._row('internal_executors', internal['id'])['status'] == 'terminated'
    assert platform.tasks.get(task.id).status == 'cancelled'


def test_cancel_reports_actual_cleanup_and_terminates_internal_records(work):
    _platform, service, workspace, _organization, role, agent, appointment = work
    task = service.create_task(role.id, workspace.id, 'Host-owned internal worker', ('Delivery',))
    execution = service.claim(appointment.id, appointment.token, task.id)
    internal = service.internal(execution.id, appointment.token, 'host-child')
    seen = []

    def cleanup(current):
        seen.append((current.id, current.status, current.cleanup))
        return True

    service.cleanup = cleanup
    service.cancel_task(task.id)
    assert seen == [(execution.id, 'cancelled', 'unknown')]
    assert service.get_execution(execution.id).cleanup == 'confirmed'
    assert service._row('internal_executors', internal['id'])['status'] == 'terminated'
    assert service.get_agent(agent.id).work_status == 'idle'


def test_cancel_via_platform_task_entry_keeps_internal_cleanup_unknown(work):
    platform, service, workspace, _organization, role, agent, appointment = work
    task = service.create_task(role.id, workspace.id, 'Platform cancellation', ('Delivery',))
    execution = service.claim(appointment.id, appointment.token, task.id)
    service.internal(execution.id, appointment.token, 'native-child')
    platform.tasks.cancel(task.id)
    assert service.get_execution(execution.id).cleanup == 'unknown'
    service.release(appointment.id, appointment.token)
    with pytest.raises(ValueError, match='resources are not confirmed cleaned'):
        service.acquire(agent.id, role.id)


@pytest.mark.parametrize('operation', ['acquire', 'switch'])
def test_appointment_rechecks_expiry_inside_atomic_transaction(work, monkeypatch, operation):
    _platform, service, workspace, organization, role, agent, appointment = work
    successor = service.register(organization.id, workspace.id, 'manual')
    now = [appointment.expires_at - 1]
    service.clock = lambda: now[0]
    if operation == 'switch':
        source = service.create_role(organization.id, 'Original appointment')
        source_appointment = service.acquire(successor.id, source.id)
    reap = service.reap

    def reap_then_expire(*args, **kwargs):
        result = reap(*args, **kwargs)
        # Simulate legal time advancement between external cleanup and transactions, not fake appointments/task states.
        now[0] = appointment.expires_at
        return result

    monkeypatch.setattr(service, 'reap', reap_then_expire)
    acquired = getattr(service, operation)(successor.id, role.id)
    assert acquired.status == 'active' and acquired.token > appointment.token
    assert service.get_appointment(appointment.id).status == 'expired'
    assert service.get_agent(agent.id).lifecycle == 'lost'
    if operation == 'switch':
        assert service.get_appointment(source_appointment.id).status == 'released'
    with pytest.raises(PermissionError):
        service.heartbeat(appointment.id, appointment.token)
