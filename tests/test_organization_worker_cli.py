"""一次性组织工作 CLI；真实本机合成子进程，不访问模型或生产配置。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from praxismesh import cli
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def world(tmp_path, monkeypatch):
    home = tmp_path / 'state'
    project = tmp_path / 'project'
    project.mkdir()
    (project / 'pyproject.toml').write_text('[project]\nname="fixture"\n')
    executable = tmp_path / 'claude'
    receipt = {'type': 'result', 'subtype': 'success', 'is_error': False,
               'result': '合成工作完成', 'session_id': 'local-fixture-session'}

    def native(value=receipt, exit_code=0):
        executable.write_text('#!' + sys.executable + '\n'
                              'import json, pathlib, sys\n'
                              'pathlib.Path("prompt.txt").write_text(sys.stdin.read())\n'
                              'pathlib.Path("delivered.txt").write_text("实际合成子进程成果")\n'
                              f'print(json.dumps({value!r}, ensure_ascii=False))\n'
                              f'sys.exit({exit_code})\n')
        executable.chmod(0o700)

    native()
    factory = lambda name, data, **options: ClaudeCodeRuntime(data, executable=str(executable))
    monkeypatch.setattr(cli, 'Platform', lambda data: Platform(data, runtime_factory=factory))
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        service = platform.organization
        organization = service.create('一次性组织工作', workspace_id=workspace.id)
        role = service.create_role(organization.id, '持续交付')
    return home, project, workspace, organization, role, native


def invoke(world, capsys, *options):
    home, project, *_ = world
    code = cli.main(['--data-home', str(home), 'org', 'lifecycle', 'work',
                     str(project), 'claude-code', *options])
    captured = capsys.readouterr()
    return code, json.loads(captured.out) if captured.out else None, captured.err


def add_task(world, goal='生成成果', priority=0):
    home, _, workspace, _, role, _ = world
    with Platform(home) as platform:
        return platform.organization.create_task(role.id, workspace.id, goal,
                                                  ['实际成果已经验证'], priority=priority)


def test_work_executes_one_claimed_task_and_preserves_unaccepted_result(world, capsys):
    home, project, _, organization, role, _ = world
    low = add_task(world, '稍后处理', priority=1)
    high = add_task(world, '当前优先工作', priority=10)
    with Platform(home) as platform:
        platform.organization.intake(organization.id, '不得扩大工具权限', 'human-rule',
                                     intent='directive', role_id=role.id)
    code, output, error = invoke(world, capsys, '--execute', '--model', 'explicit-fixture-model')
    assert code == 0 and not error
    assert output['reason'] == 'claimed'
    assert output['execution']['task_id'] == high.id
    assert output['execution']['run_id'] == output['run']['id']
    assert output['appointment']['agent_id'] == output['agent']['id']
    assert output['agent']['model'] == 'explicit-fixture-model'
    assert output['run']['status'] == 'succeeded'
    assert output['task_status'] == 'running'  # 收据不是用户验收。
    assert output['native_permissions_changed'] is False
    assert (project / 'delivered.txt').read_text() == '实际合成子进程成果'
    assert '不得扩大工具权限' in (project / 'prompt.txt').read_text()
    with Platform(home) as platform:
        assert platform.tasks.get(low.id).status == 'ready'
        assert len(platform.tasks.runs(high.id)) == 1
        assert platform.tasks.runs(low.id) == []
        saved = platform.organization.get_execution(output['execution']['id'])
        assert saved.checkpoint['runtime_result']['receipt']['session_id'] == 'local-fixture-session'
        # 用户实际读取成果后，使用返回的真实执行和代次验收，不重新执行模型。
        platform.organization.finish(saved.id, saved.token, 'done',
                                      {'实际成果已经验证': '已读取delivered.txt并核对实际合成子进程成果'})
        assert platform.tasks.get(high.id).status == 'done'


@pytest.mark.parametrize('specified_role', [False, True])
def test_idle_work_never_constructs_runtime_or_creates_task(world, capsys, monkeypatch, specified_role):
    home, project, _, _, role, _ = world
    monkeypatch.setattr(cli, 'Platform', lambda data: Platform(
        data, runtime_factory=lambda *args, **kwargs: pytest.fail('空闲不能调用 Runtime')))
    options = ['--execute'] + (['--role-id', role.id] if specified_role else [])
    code, output, error = invoke(world, capsys, *options)
    assert code == 0 and not error
    assert output['reason'] == 'no_ready_work'
    assert output['run'] is None and output['execution'] is None and output['task_status'] is None
    assert bool(output['appointment']) == specified_role
    assert not (project / 'delivered.txt').exists()
    with Platform(home) as platform:
        assert platform.organization.queue(role.id) == []
        assert len(platform.organization.agents(output['agent']['organization_id'])) == 1


@pytest.mark.parametrize('options', [[], ['--execute', '--timeout', 'nan'],
                                     ['--execute', '--timeout', '0'],
                                     ['--execute', '--timeout', '-1'],
                                     ['--execute', '--timeout', 'inf']])
def test_missing_authorization_or_invalid_timeout_has_no_agent_or_run(world, capsys, options):
    home, project, _, organization, _, _ = world
    task = add_task(world)
    code, output, error = invoke(world, capsys, *options)
    assert code == 2 and output is None
    assert json.loads(error)['error']['type'] in {'PermissionError', 'ValueError'}
    assert not (project / 'delivered.txt').exists()
    with Platform(home) as platform:
        assert platform.organization.agents(organization.id) == []
        assert platform.tasks.get(task.id).status == 'ready'
        assert platform.tasks.runs(task.id) == []


@pytest.mark.parametrize(('receipt', 'native_exit', 'status'), [
    ({'type': 'result', 'subtype': 'error', 'is_error': True}, 1, 'failed'),
    ({'type': 'result', 'subtype': 'success', 'is_error': False,
      'permission_denials': [{'tool_name': 'Write'}]}, 0, 'blocked'),
    ({'result': '未知协议不等于成功'}, 0, 'unknown'),
])
def test_native_failure_denial_or_unknown_returns_nonzero_without_replay(
        world, capsys, receipt, native_exit, status):
    home, _, _, _, _, native = world
    task = add_task(world)
    native(receipt, native_exit)
    code, output, error = invoke(world, capsys, '--execute')
    assert code == 2 and not error
    assert output['run']['status'] == status
    assert output['task_status'] != 'done'
    with Platform(home) as platform:
        assert len(platform.tasks.runs(task.id)) == 1
        assert len(platform.organization.executions(task_id=task.id)) == 1


@pytest.mark.parametrize('failure', ['runtime-preflight', 'unknown-session'])
def test_startup_error_fences_new_agent_without_discarding_work(world, capsys, monkeypatch, failure):
    home, project, _, organization, role, _ = world
    task = add_task(world)
    if failure == 'runtime-preflight':
        def reject(*args, **kwargs):
            raise ValueError('合成 Runtime 前置检查失败')
        monkeypatch.setattr(cli, 'Platform', lambda data: Platform(data, runtime_factory=reject))
        options = []
    else:
        options = ['--session-id', 'unregistered-session']
    code, output, error = invoke(world, capsys, '--execute', *options)
    assert code == 2 and output is None
    expected_error = 'PermissionError' if failure == 'unknown-session' else 'ValueError'
    assert json.loads(error)['error']['type'] == expected_error
    assert not (project / 'delivered.txt').exists()
    with Platform(home) as platform:
        agents = platform.organization.agents(organization.id)
        assert len(agents) == 1 and agents[0].lifecycle == 'closed'
        assert not any(appointment['status'] == 'active'
                       for appointment in platform.organization.snapshot(organization.id)['appointments'])
        assert platform.tasks.get(task.id).owner_role_id == role.id
        assert platform.tasks.get(task.id).status == 'interrupted'
        assert platform.tasks.runs(task.id) == []
        assert platform.organization.executions(task_id=task.id)[0].status == 'interrupted'


def test_real_cli_process_uses_one_entrypoint_without_copying_identity(world):
    home, project, _, _, _, _ = world
    task = add_task(world)
    root = Path(__file__).resolve().parents[1]
    environment = os.environ | {'PYTHONPATH': str(root),
                                'PATH': str(home.parent) + os.pathsep + os.environ['PATH']}
    result = subprocess.run([sys.executable, '-m', 'praxismesh', '--data-home', str(home),
                             'org', 'lifecycle', 'work', str(project), 'claude-code',
                             '--execute', '--timeout', '10'], cwd=root,
                            env=environment, capture_output=True, text=True, timeout=20, check=False)
    assert result.returncode == 0, result.stderr
    output = json.loads(result.stdout)
    assert output['run']['status'] == 'succeeded'
    assert output['execution']['task_id'] == task.id
    assert (project / 'delivered.txt').read_text() == '实际合成子进程成果'
