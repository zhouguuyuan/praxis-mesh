"""真实 SQLite 与独立进程验证；不调用模型或用户安装的 Runtime。"""
import json
import sqlite3
import subprocess
import sys

import pytest

from praxismesh.cli import main
from praxismesh.commands import CommandAlreadyFailed, CommandConflict, request
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def state(tmp_path):
    project = tmp_path / 'project'
    project.mkdir()
    with Platform(tmp_path / 'state') as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, '恢复测试', acceptance=['有实测结果'])
        yield api, task


@pytest.mark.parametrize('with_run', [False, True])
def test_crash_requires_explicit_resolution_and_never_replays(state, with_run, capsys):
    api, task = state
    home = str(api.store.home)
    # 在 reservation 之后、启动原生 Runtime 之前退出；不运行 finally 或异常处理器。
    child = '''
import os, sys
from praxismesh.sdk import Platform
from praxismesh.commands import request
from praxismesh.context import ContextEngine
api = Platform(sys.argv[1])
if sys.argv[3] == 'True':
    from praxismesh.runtime import ClaudeCodeRuntime
    api._runtime_factory = lambda name, home: ClaudeCodeRuntime(home, executable='/not-a-provider')
    ContextEngine.build = lambda *a, **kw: os._exit(55)
    api.run(sys.argv[2], 'claude-code', idempotency_key='lost')
else:
    api.commands.dispatch(request('fixture', 'lost'), lambda _: os._exit(55))
'''
    result = subprocess.run([sys.executable, '-c', child, home, task.id, str(with_run)], timeout=15, check=False)
    assert result.returncode == 55
    record = api.commands.get('lost')
    assert record.status == 'pending'
    with pytest.raises(PermissionError):
        api.commands.resolve_interrupted(record.command_id, owner_stopped=False)
    args = ['--data-home', home]
    assert main([*args, 'pending-commands']) == 0
    pending, = json.loads(capsys.readouterr().out)
    assert pending['command_id'] == record.command_id and 'payload' not in pending
    if with_run:
        with pytest.raises(CommandConflict, match='recover'):
            api.commands.resolve_interrupted(record.command_id, owner_stopped=True)
        run, = api.tasks.runs(task.id)
        for _ in range(2):
            assert main([*args, 'recover', run.id, '--owner-stopped', '--idempotency-key', 'recover-once']) == 0
            assert json.loads(capsys.readouterr().out)['status'] == 'unknown'
        assert api.execution.attempt_for(run.id).status == 'unknown'
        with pytest.raises(CommandAlreadyFailed):
            api.run(task.id, 'claude-code', idempotency_key='lost')
        assert len(api.tasks.runs(task.id)) == 1
    else:
        assert main([*args, 'resolve-command', record.command_id, '--owner-stopped']) == 0
        with pytest.raises(CommandAlreadyFailed):
            api.commands.dispatch(request('fixture', 'lost'), lambda _: pytest.fail('不可重放'))
    assert api.commands.get('lost').error['type'] == 'UnknownExecution'
    with pytest.raises(CommandConflict):
        api.commands.resolve_interrupted(record.command_id, owner_stopped=True)


def test_cli_retry_and_exact_attempt_lineage(state, capsys, monkeypatch, tmp_path):
    api, task = state
    executable = tmp_path / 'fixture'
    executable.write_text(f'#!{sys.executable}\nimport sys\nsys.stdin.read()\n'
                          'print(\'{"type":"result","subtype":"success","is_error":false,'
                          '"result":"ok","session_id":"same"}\')\n')
    executable.chmod(0o700)
    monkeypatch.setattr('praxismesh.runtime.runtime_for', lambda name, home: ClaudeCodeRuntime(home, executable=str(executable)))
    args = ['--data-home', str(api.store.home)]
    launch = [*args, 'run', task.id, '--runtime', 'claude-code']
    assert main([*launch, '--idempotency-key', 'launch']) == 0
    run_id = json.loads(capsys.readouterr().out)['id']
    assert main([*launch, '--idempotency-key', 'launch']) == 0
    assert json.loads(capsys.readouterr().out)['id'] == run_id
    assert len(api.tasks.runs(task.id)) == 1
    for _ in range(2):
        assert main([*args, 'cancel', run_id, '--idempotency-key', 'cancel']) == 2
        assert '没有可取消' in capsys.readouterr().err
    assert api.commands.get('cancel').result['payload']['requested'] is False
    coordinator = api.execution
    first = coordinator.attempt_for(run_id)
    other = api.create_task(task.workspace_id, '另一任务', acceptance=['隔离'])
    with pytest.raises(sqlite3.IntegrityError, match='task does not match'):
        with api.store.transaction() as db:
            db.execute('UPDATE run_attempts SET task_id=? WHERE id=?', (other.id, first.attempt_id))
    grant = coordinator.grant_execution(task.id, 'claude-code', session_id='same', idempotency_key='grant')
    assert grant == coordinator.grant_execution(task.id, 'claude-code', session_id='same', idempotency_key='grant')
    bad = request('execution.resume', 'wrong', task_id=task.id, grant_id=grant.grant_id,
                  resume_from_attempt_id='missing')
    with pytest.raises(PermissionError):
        coordinator.submit_attempt(bad, grant)
    cmd = request('execution.resume', 'resume', task_id=task.id, grant_id=grant.grant_id,
                  resume_from_attempt_id=first.attempt_id)
    second = coordinator.resume_attempt(cmd, first.attempt_id, grant)
    assert second.resumed_from_attempt_id == first.attempt_id and second.status == 'succeeded'
    assert main([*launch, '--resume-from', run_id]) == 0
    third = coordinator.attempt_for(json.loads(capsys.readouterr().out)['id'])
    assert third.resumed_from_attempt_id == first.attempt_id
    assert len(api.tasks.runs(task.id)) == 3
