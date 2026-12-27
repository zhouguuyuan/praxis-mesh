import json

import pytest

from praxismesh.cli import main
from praxismesh.sdk import Platform


def test_patrol_commands_across_independent_cli_invocations(tmp_path, capsys):
    home, root = tmp_path / 'data', tmp_path / 'project'
    root.mkdir()
    with Platform(home) as p:
        w = p.workspaces.attach(root)
        s = p.organization
        org = s.create('org', workspace_id=w.id)
        role = s.create_role(org.id, 'role')
        agent = s.register(org.id, w.id, 'local-ui', capabilities=['headed-super'])
        lease = s.acquire(agent.id, role.id)
        planner, a, b = [s.create_task(role.id, w.id, goal, ['checked']) for goal in ('plan', 'a', 'b')]
        execution = s.claim(lease.id, lease.token, planner.id)

    def cli(*args):
        assert main(['--data-home', str(home), *args]) == 0
        return json.loads(capsys.readouterr().out)

    result = cli('patrol', 'schedule', planner.id, '--member', a.id, '--stale-after', '900')
    assert result['job']['interval_seconds'] == 600
    assert not result['job']['enabled'] and result['job']['config']['stale_after'] == 900
    assert cli('automation', 'tick', '--patrol-only') == []
    cli('patrol', 'add', planner.id, '--member', b.id)
    cli('automation', 'enable', result['job']['id'])
    tick = cli('automation', 'worker', '--max-ticks', '1', '--patrol-only')
    assert tick['dispatched'][0]['state'] == 'dispatched'
    binding = [execution.id, str(execution.token)]
    mail = cli('patrol', 'wait', *binding, '--timeout', '0')['message']
    assert {item['task_id'] for item in mail['members']} == {a.id, b.id}
    assert cli('patrol', 'ack', *binding, mail['id'])['acknowledged'] == mail['id']
    assert cli('patrol', 'status', planner.id)['unread'] == 0
    assert main(['--data-home', str(home), 'patrol', 'wait', *binding, '--timeout', '60.1']) == 2
    assert 'timeout' in json.loads(capsys.readouterr().err)['error']['message']


def test_patrol_help_mentions_headed_super_and_no_model_execution(capsys):
    with pytest.raises(SystemExit):
        main(['patrol', '--help'])
    help_text = capsys.readouterr().out
    assert 'headed-super' in help_text and '无互发' in help_text and '不执行模型' in help_text
