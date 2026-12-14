"""Actual appointee exit leaves organization work, artifacts and recovery ownership intact."""
import pytest

from praxismesh.sdk import Platform


def test_all_working_agents_exit_then_restart_and_successor_recovers_actual_work(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    home = tmp_path / 'state'
    records = []
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('Organization survives every executor’s exit', workspace_id=workspace.id)
        for name in ('alpha', 'beta'):
            role = service.create_role(org.id, name)
            task = service.create_task(role.id, workspace.id, 'Retain ' + name + ' unfinished work', ('Verifiable delivery',))
            agent = service.register(org.id, workspace.id, 'manual')
            lease = service.acquire(agent.id, role.id)
            execution = service.claim(lease.id, lease.token, task.id)
            artifact = name + '.txt'
            service.write_file(execution.id, lease.token, artifact, name + ' Existing artifacts')
            checkpoint = {'artifacts': [artifact], 'remaining': ['Check existing artifacts first']}
            service.checkpoint(execution.id, lease.token, checkpoint)
            service.remember(org.id, 'role', role.id, name + ' persistent knowledge', 'core-program-before-exit')
            service.remember(org.id, 'role', role.id, name + ' effective constraints', 'human', kind='constraint')
            records.append((role, task, agent, lease, execution, artifact, checkpoint))
        assert len(service.agents(org.id)) == 2
        assert all(agent.lifecycle == 'alive' for agent in service.agents(org.id))
        first = records[0]
        service.prepare_effect(first[4].id, first[3].token, 'verify-before-replay', 'Record unverified state only, without external actions')
        for _role, task, agent, lease, execution, _artifact, _checkpoint in records:
            assert service.close_agent(agent.id).lifecycle == 'closed'
            assert platform.tasks.get(task.id).status == 'interrupted'
            assert service.get_appointment(lease.id).status == 'revoked'
            with pytest.raises(PermissionError):
                service.checkpoint(execution.id, lease.token, {'obsolete': True})
        assert all(agent.lifecycle == 'closed' for agent in service.agents(org.id))
        offline = [service.send(org.id, role.id, 'Offline question after all Agents exit',
                                task_id=task.id, kind='request', mode='assistance')
                   for role, task, *_rest in records]

    with Platform(home) as restarted:
        service = restarted.organization
        assert service.get(org.id).status == 'active'
        assert len(service.agents(org.id)) == 2
        assert all(agent.lifecycle == 'closed' for agent in service.agents(org.id))
        for role, task, _agent, lease, execution, artifact, checkpoint in records:
            assert service.get_role(role.id).status == 'active'
            queued = next(item for item in service.queue(role.id) if item['id'] == task.id)
            assert queued['status'] == 'interrupted' and queued['owner_role_id'] == role.id
            assert queued['progress'] == checkpoint
            assert (project / artifact).read_text() == role.name + ' Existing artifacts'
            assert any(memory.content == role.name + ' persistent knowledge'
                       for memory in service.memories(org.id, 'role', role.id))
            assert restarted.tasks.runs(task.id) == []
            with pytest.raises(PermissionError):
                service.checkpoint(execution.id, lease.token, {'after_restart': 'obsolete'})

        role, task, old_agent, old_lease, old_execution, artifact, checkpoint = records[0]
        selected = restarted.organization_lifecycle.start(
            project, 'manual', org_id=org.id, human_role_id=role.id)
        assert selected.agent.id != old_agent.id
        assert selected.appointment.token > old_lease.token
        assert selected.execution.id != old_execution.id
        assert selected.execution.task_id == task.id
        context = service.build_context(selected.execution.id, selected.appointment.token)
        assert context['task']['owner_role_id'] == role.id
        assert context['recovery']['checkpoint'] == checkpoint
        assert context['recovery']['effects'][0]['status'] == 'unknown'
        assert [item['content'] for item in context['instructions']] == [role.name + ' effective constraints']
        assert offline[0].id in {message['id'] for message in context['inbox']}
        assert (project / artifact).read_text() == role.name + ' Existing artifacts'
        with pytest.raises(ValueError, match='unknown'):
            service.prepare_effect(selected.execution.id, selected.appointment.token,
                                   'verify-before-replay', 'Never blindly replay old operations')
        assert restarted.tasks.runs(task.id) == []
        assert restarted.tasks.get(records[1][1].id).owner_role_id == records[1][0].id
        assert restarted.tasks.get(records[1][1].id).status == 'interrupted'
