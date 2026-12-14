"""Actual CLI reopens SQLite per invocation and consumes the same RoleFiles producer."""
import json

from praxismesh.cli import main


def test_cli_template_import_update_and_role_task_context(tmp_path, capsys):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    directory = tmp_path / 'research'

    def invoke(*arguments, expected=0):
        code = main(['--data-home', str(home), *map(str, arguments)])
        captured = capsys.readouterr()
        assert code == expected, captured.err or captured.out
        if expected:
            assert not captured.out
            return json.loads(captured.err)
        assert not captured.err
        return json.loads(captured.out)

    workspace = invoke('workspace', 'attach', project, '--kind', 'persistent')
    organization = invoke('org', 'create', 'File-role organization', '--workspace-id', workspace['id'])
    result = invoke('org', 'role', 'template', directory, '--name', 'Research')
    assert result['applied'] is False
    assert invoke('org', 'role', 'list', organization['id']) == []
    (directory / 'instructions.md').write_text('Formal role directive\n', encoding='utf-8')
    imported = invoke('org', 'role', 'import', organization['id'], directory)
    role = imported['role']
    assert role['name'] == 'Research' and imported['native_permissions_changed'] is False
    assert invoke('org', 'role', 'import', organization['id'], directory, '--role-id', role['id'])['changed'] is False
    error = invoke('org', 'role', 'import', organization['id'], directory, expected=2)
    assert 'role_id' in error['error']['message']
    task = invoke('org', 'task', 'create', role['id'], workspace['id'], 'Use file-defined responsibility', '--accept', 'Inspected')
    agent = invoke('org', 'agent', 'register', organization['id'], workspace['id'], 'manual')
    appointment = invoke('org', 'appointment', 'acquire', agent['id'], role['id'])
    execution = invoke('org', 'task', 'claim', appointment['id'], appointment['token'], '--task-id', task['id'])
    context = invoke('org', 'execution', 'context', execution['id'], appointment['token'])
    assert [item['content'] for item in context['instructions']] == ['Formal role directive\n']
    (directory / 'instructions.md').write_text('Explicitly updated directive\n', encoding='utf-8')
    updated = invoke('org', 'role', 'import', organization['id'], directory, '--role-id', role['id'])
    assert updated['changed'] is True and updated['role']['id'] == role['id']
    context = invoke('org', 'execution', 'context', execution['id'], appointment['token'])
    assert [item['content'] for item in context['instructions']] == ['Explicitly updated directive\n']
    queued = invoke('org', 'task', 'list', role['id'])
    assert next(item for item in queued if item['id'] == task['id'])['owner_role_id'] == role['id']


def test_cli_rejects_runtime_fields_without_partial_roles(tmp_path, capsys):
    home = tmp_path / 'state'
    directory = tmp_path / 'role'
    assert main(['--data-home', str(home), 'org', 'create', 'No automatic execution']) == 0
    organization = json.loads(capsys.readouterr().out)
    assert main(['--data-home', str(home), 'org', 'role', 'template', str(directory)]) == 0
    capsys.readouterr()
    with (directory / 'role.toml').open('a', encoding='utf-8') as stream:
        stream.write('command = "should-not-run"\n')
    assert main(['--data-home', str(home), 'org', 'role', 'import', organization['id'], str(directory)]) == 2
    error = json.loads(capsys.readouterr().err)
    assert 'native permissions' in error['error']['message']
    assert main(['--data-home', str(home), 'org', 'role', 'list', organization['id']]) == 0
    assert json.loads(capsys.readouterr().out) == []
