"""Message identity comes from controlled send-time execution, never current appointments/arbitrary sender labels."""
from dataclasses import asdict

import pytest

from praxismesh.organization_collaboration import OrganizationCollaboration
from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Historical message responsibility', workspace_id=workspace.id)
        source = service.create_role(org.id, 'Original developer Role')
        target = service.create_role(org.id, 'Specialist responsibility')
        other = service.create_role(org.id, 'Later responsibility')
        agent = service.register(org.id, workspace.id, 'manual')
        appointment = service.acquire(agent.id, source.id)
        task = service.create_task(source.id, workspace.id, 'Independent delivery', ['Verifiable'])
        execution = service.claim(appointment.id, appointment.token, task.id)
        collaboration = OrganizationCollaboration(service)
        request = collaboration.request(execution.id, appointment.token, target.id, 'Explicit specialist request', 'request-1')
        yield platform, workspace, org, source, target, other, agent, appointment, execution, request


def identity(message):
    return {key: value for key, value in asdict(message).items() if key.startswith('sender_')}


def test_request_projects_original_sender_after_role_switch_archive_and_reopen(world):
    platform, _workspace, _org, source, target, other, agent, appointment, execution, request = world
    service = platform.organization
    expected = {'sender_agent_id': agent.id, 'sender_role_id': source.id,
                'sender_execution_id': execution.id, 'sender_appointment_id': appointment.id}
    target_task = platform.tasks.get(request['target_task_id'])
    assert identity(service.inbox(target.id, target_task.slice_id)[0]) == expected
    service.switch(agent.id, other.id)
    platform.organization_evolution.transfer(source.id, other.id)
    assert service.get_role(source.id).status == 'archived'
    with Platform(platform.store.home) as restarted:
        message = restarted.organization.inbox(target.id, target_task.slice_id)[0]
        assert identity(message) == expected
        assert 'fencing_token' not in asdict(message) and 'token' not in asdict(message)
        assert message.sender == agent.id


def test_reply_return_and_inbox_preserve_original_sender_after_task_transfer(world):
    platform, workspace, _org, _source, target, other, _, _, _, request = world
    service = platform.organization
    selected = platform.organization_lifecycle.start(workspace.root, 'manual', human_task_id=request['target_task_id'])
    reply = service.reply(selected.execution.id, selected.appointment.token, request['message_id'], 'Verified specialist advice')
    expected = {'sender_agent_id': selected.agent.id, 'sender_role_id': target.id,
                'sender_execution_id': selected.execution.id, 'sender_appointment_id': selected.appointment.id}
    assert identity(reply) == expected
    service.close_agent(selected.agent.id)
    platform.organization_evolution.transfer(target.id, other.id)
    messages = service.inbox(other.id, platform.tasks.get(request['target_task_id']).slice_id)
    restored = next(message for message in messages if message.id == reply.id)
    assert restored.role_id == other.id and restored.sender_role_id == target.id
    assert identity(restored) == expected


@pytest.mark.parametrize('sender', ['human', 'agent-label'])
def test_unverified_sender_label_does_not_create_verified_agent_identity(world, sender):
    platform, _, org, _, target, _, agent, _, _, _ = world
    label = agent.id if sender == 'agent-label' else sender
    message = platform.organization.send(org.id, target.id, 'Preserve original labels without guessing responsibility', sender=label)
    assert message.sender == label
    assert identity(message) == {'sender_agent_id': None, 'sender_role_id': None,
                                 'sender_execution_id': None, 'sender_appointment_id': None}
