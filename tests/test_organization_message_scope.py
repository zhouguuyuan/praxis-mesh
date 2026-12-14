"""Persistent Task message ownership/slice isolation with temporary SQLite only."""
import pytest

from praxismesh.sdk import Platform


@pytest.fixture
def organization(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Task message isolation', workspace_id=workspace.id)
        role = service.create_role(org.id, 'Ongoing responsibility')
        tasks = [service.create_task(role.id, workspace.id, goal, ['Delivery'])
                 for goal in ('Current task', 'Other task')]
        yield platform, service, org, role, tasks


def claim(service, org, role, task):
    agent = service.register(org.id, task.workspace_id, 'manual')
    appointment = service.acquire(agent.id, role.id)
    return appointment, service.claim(appointment.id, appointment.token, task.id)


def test_task_message_derives_slice_without_exposing_it_to_public_or_sibling(organization):
    platform, service, org, role, (task, sibling) = organization
    public = service.send(org.id, role.id, 'Public Role information')
    private = service.send(org.id, role.id, 'Belongs to this task only', task_id=task.id)
    assert private.slice_id == task.slice_id
    assert [item.id for item in service.inbox(role.id)] == [public.id]
    assert {item.id for item in service.inbox(role.id, sibling.slice_id)} == {public.id}
    assert {item.id for item in service.inbox(role.id, task.slice_id)} == {public.id, private.id}
    row = platform.store.connection.execute(
        'SELECT slice_id FROM organization_messages WHERE id=?', (private.id,)).fetchone()
    assert row[0] == task.slice_id


@pytest.mark.parametrize('entry', ['intake', 'resolve', 'router'])
def test_task_intake_notification_is_replyable_only_by_its_actual_execution(organization, entry):
    platform, service, org, role, (task, sibling) = organization
    if entry == 'intake':
        record = service.intake(org.id, 'Please complete this task', 'direct', intent='task',
                                role_id=role.id, workspace_id=task.workspace_id)
        task = platform.tasks.get(record['task_id'])
    elif entry == 'resolve':
        record = service.intake(org.id, 'Please check task constraints', 'resolve')
        service.resolve_intake(record['id'], 'directive', role_id=role.id, task_id=task.id)
    else:
        platform.organization_router().receive(org.id, 'Preserve this task’s compatibility', 'router',
                                              intent='directive', role_id=role.id, task_id=task.id)
    assert service.inbox(role.id) == []
    assert service.inbox(role.id, sibling.slice_id) == []
    messages = service.inbox(role.id, task.slice_id)
    assert len(messages) == 1 and messages[0].slice_id == task.slice_id
    appointment, execution = claim(service, org, role, task)
    reply = service.reply(execution.id, appointment.token, messages[0].id, 'Current task information checked')
    assert reply.reply_to == messages[0].id and reply.slice_id == task.slice_id
    assert reply.sender == execution.agent_id
    assert service.inbox(role.id) == []
    assert service.inbox(role.id, task.slice_id)[0].status == 'handled'
    service.release(appointment.id, appointment.token)
    sibling_appointment, sibling_execution = claim(service, org, role, sibling)
    with pytest.raises(PermissionError):
        service.reply(sibling_execution.id, sibling_appointment.token, messages[0].id, 'Cross-task reply')
    with pytest.raises(PermissionError):
        service.reply(execution.id, appointment.token, messages[0].id, 'Expired execution reply')


def test_task_message_rejects_explicit_wrong_slice_and_cross_slice_reply_atomically(organization):
    platform, service, org, role, (task, sibling) = organization
    parent = service.send(org.id, role.id, 'Current task request', task_id=task.id)
    before = platform.store.connection.execute('SELECT count(*) FROM organization_messages').fetchone()[0]
    for options in ({'task_id': task.id, 'slice_id': sibling.slice_id},
                    {'reply_to': parent.id, 'kind': 'reply'},
                    {'task_id': sibling.id, 'reply_to': parent.id, 'kind': 'reply'}):
        with pytest.raises(PermissionError):
            service.send(org.id, role.id, 'No public/cross-slice reply', **options)
    assert platform.store.connection.execute('SELECT count(*) FROM organization_messages').fetchone()[0] == before
    assert service.inbox(role.id, task.slice_id)[0].status == 'unread'


def test_historical_null_slice_is_derived_on_read_and_survives_restart(organization):
    platform, service, org, role, (task, sibling) = organization
    message = service.send(org.id, role.id, 'Historical private task information', task_id=task.id, slice_id=task.slice_id)
    # Simulate legacy writes; sender fixes alone cannot protect existing records.
    with platform.store.transaction() as db:
        db.execute('UPDATE organization_messages SET slice_id=NULL WHERE id=?', (message.id,))
    with Platform(platform.store.home) as restarted:
        restored = restarted.organization
        assert restored.inbox(role.id) == []
        assert restored.inbox(role.id, sibling.slice_id) == []
        visible = restored.inbox(role.id, task.slice_id)
        assert len(visible) == 1 and visible[0].slice_id == task.slice_id
        appointment, execution = claim(restored, org, role, task)
        assert restored.build_context(execution.id, appointment.token)['inbox'][0]['id'] == message.id
        reply = restored.reply(execution.id, appointment.token, message.id, 'Actual successor reply')
        assert reply.slice_id == task.slice_id
        with pytest.raises(PermissionError):
            restored.send(org.id, role.id, 'Never reply to historical private information in public inboxes',
                          reply_to=message.id, kind='reply')


def test_explicit_collaboration_slice_without_task_remains_supported(organization):
    _, service, org, role, _ = organization
    message = service.send(org.id, role.id, 'Temporary cross-role collaboration', slice_id='explicit-collaboration')
    assert service.inbox(role.id) == []
    assert [item.id for item in service.inbox(role.id, 'explicit-collaboration')] == [message.id]
