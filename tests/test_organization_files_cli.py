"""CLI 逐次重开数据库，组织目录不成为实时状态的第二真源。"""
import json

from praxismesh.cli import main


def test_cli_definition_import_and_explicit_role_start(tmp_path, capsys):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    directory = tmp_path / 'definition'

    def invoke(*arguments, expected=0):
        code = main(['--data-home', str(home), *map(str, arguments)])
        captured = capsys.readouterr()
        assert code == expected, captured.err or captured.out
        assert not (captured.out if expected else captured.err)
        return json.loads(captured.err if expected else captured.out)

    workspace = invoke('workspace', 'attach', project, '--kind', 'persistent')
    template = invoke('org', 'definition', 'template', directory, '--name', '文件组织')
    assert template['applied'] is False
    assert invoke('org', 'list') == []
    instructions = directory / 'roles' / 'generalist' / 'instructions.md'
    instructions.write_text('正式工作指令。\n', encoding='utf-8')
    imported = invoke('org', 'definition', 'import', directory, '--workspace-id', workspace['id'])
    org_id, role_id = imported['organization']['id'], imported['roles'][0]['role']['id']
    repeated = invoke('org', 'definition', 'import', directory)
    assert repeated['organization']['id'] == org_id and repeated['changed'] is False
    assert invoke('org', 'list', '--workspace-id', workspace['id'])[0]['id'] == org_id
    task = invoke('org', 'task', 'create', role_id, workspace['id'], '验证目录入口', '--accept', '已验证')
    selected = invoke('org', 'lifecycle', 'start', project, 'manual', '--organization-id', org_id, '--role-id', role_id)
    execution, appointment = selected['execution'], selected['appointment']
    assert execution['task_id'] == task['id'] and appointment['role_id'] == role_id
    context = invoke('org', 'execution', 'context', execution['id'], appointment['token'])
    assert [item['content'] for item in context['instructions']] == ['正式工作指令。\n']
    instructions.write_text('导入后方可生效。\n', encoding='utf-8')
    unchanged = invoke('org', 'execution', 'context', execution['id'], appointment['token'])
    assert unchanged['instructions'] == context['instructions']
    updated = invoke('org', 'definition', 'import', directory, '--organization-id', org_id)
    assert updated['changed'] is True and updated['roles'][0]['role']['id'] == role_id
    context = invoke('org', 'execution', 'context', execution['id'], appointment['token'])
    assert [item['content'] for item in context['instructions']] == ['导入后方可生效。\n']
    assert invoke('org', 'task', 'list', role_id)[0]['id'] == task['id']
    manifest = directory / 'organization.toml'
    manifest.write_text(manifest.read_text(encoding='utf-8').replace('kind = "persistent"', 'kind = "persistent"\nmodel = "automatic"'), encoding='utf-8')
    error = invoke('org', 'definition', 'import', directory, expected=2)
    assert '模型' in error['error']['message']
    assert invoke('org', 'show', org_id)['name'] == '文件组织'


def test_cli_existing_organization_binding_and_invalid_workspace_are_atomic(tmp_path, capsys):
    home, directory = tmp_path / 'state', tmp_path / 'definition'

    def invoke(*arguments, expected=0):
        result = main(['--data-home', str(home), *map(str, arguments)])
        captured = capsys.readouterr()
        assert result == expected, captured.err or captured.out
        return json.loads(captured.err if expected else captured.out)

    invoke('org', 'definition', 'template', directory, '--name', '新名称', '--kind', 'temporary')
    invoke('org', 'definition', 'import', directory, '--workspace-id', 'missing', expected=2)
    assert invoke('org', 'list') == []
    org = invoke('org', 'create', '既有组织')
    imported = invoke('org', 'definition', 'import', directory, '--organization-id', org['id'])
    assert imported['organization']['id'] == org['id']
    assert imported['organization']['name'] == '新名称' and imported['organization']['kind'] == 'temporary'
    assert len(invoke('org', 'list')) == 1
