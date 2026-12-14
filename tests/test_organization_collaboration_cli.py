"""Explicit cross-role CLI requests/SDK replies share persisted records, without models."""
import json

from praxismesh.cli import main
from praxismesh.sdk import Platform


def test_cli_request_result_and_explicit_source_identity(tmp_path, capsys):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(home) as platform:
        service = platform.organization
        workspace = platform.workspaces.attach(project)
        org = service.create('CLI collaboration', workspace_id=workspace.id)
        source = service.create_role(org.id, 'Developer')
        target = service.create_role(org.id, 'Specialist')
        task = service.create_task(source.id, workspace.id, 'Private source task', ['Delivery'], context='Private source context')
        agent = service.register(org.id, workspace.id, 'manual')
        lease = service.acquire(agent.id, source.id)
        execution = service.claim(lease.id, lease.token, task.id)

    def invoke(*arguments, expected=0):
        code = main(['--data-home', str(home), 'org', 'execution', *map(str, arguments)])
        captured = capsys.readouterr()
        assert code == expected, captured.err or captured.out
        if expected:
            assert not captured.out
            return json.loads(captured.err)
        assert not captured.err
        return json.loads(captured.out)

    args = ('request', execution.id, lease.token, '--target-role-id', target.id,
            '--request-id', 'cli-1', '--content', 'Explicitly shareable question', '--mode', 'collaboration')
    result = invoke(*args)
    assert result['status'] == 'requested' and result['mode'] == 'collaboration'
    assert result['native_permissions_changed'] is False
    assert invoke(*args)['message_id'] == result['message_id']
    pending = invoke('request-result', execution.id, lease.token, '--request-id', 'cli-1')
    assert pending['replies'] == []
    with Platform(home) as platform:
        service = platform.organization
        target_task = platform.tasks.get(result['target_task_id'])
        assert 'Private source' not in json.dumps(target_task.__dict__, ensure_ascii=False)
        specialist = service.register(org.id, workspace.id, 'manual')
        specialist_lease = service.acquire(specialist.id, target.id)
        specialist_execution = service.claim(specialist_lease.id, specialist_lease.token, target_task.id)
        reply = service.reply(specialist_execution.id, specialist_lease.token, result['message_id'], 'Actual correlated specialist reply')
    answered = invoke('request-result', execution.id, lease.token, '--request-id', 'cli-1')
    assert answered['status'] == 'answered' and answered['replies'][0]['id'] == reply.id
    assert answered['replies'][0]['content'] == reply.content
    with Platform(home) as platform:
        assert platform.tasks.get(task.id).owner_role_id == source.id
        assert len(platform.organization.queue(target.id)) == 1
        platform.organization.revoke(lease.id)
    assert invoke(*args, expected=2)['error']['message']
    assert invoke('request-result', execution.id, lease.token, '--request-id', 'cli-1', expected=2)['error']['message']
