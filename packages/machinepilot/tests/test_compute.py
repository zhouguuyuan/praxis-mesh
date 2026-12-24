"""计算入口的预算、预览和失败路径；不需要安装计算依赖。"""
import json
import os
import sys

import pytest
from machinepilot import cli, compute


def test_cgroup_ancestor_and_unlimited(tmp_path):
    parent = tmp_path / 'parent'
    child = parent / 'leaf'
    child.mkdir(parents=True)
    (parent / 'cpu.max').write_text('150000 100000')
    (child / 'cpu.max').write_text('max 100000')
    (parent / 'memory.max').write_text('1000')
    (parent / 'memory.current').write_text('900')
    (child / 'memory.max').write_text('500')
    (child / 'memory.current').write_text('100')
    assert compute.cgroup_limits('/parent/leaf', tmp_path) == (1.5, 100)
    assert compute.cgroup_limits('/missing', tmp_path) == (None, None)


def test_pool_limits():
    env = compute.thread_env(8, 3, {'OPENBLAS_NUM_THREADS': '1', 'OMP_NUM_THREADS': '4,2'})
    assert env['OPENBLAS_NUM_THREADS'] == '1'
    assert env['OMP_NUM_THREADS'] == env['NUMBA_NUM_THREADS'] == env['POLARS_MAX_THREADS'] == '2'
    with pytest.raises(ValueError):
        compute.thread_env(1, 2, {})


@pytest.fixture
def budget(monkeypatch):
    value = {'cpu_budget': 4, 'physical_cores': 2, 'available_bytes': 4 << 30,
             'cgroup_headroom_bytes': None, 'swap_used_pct': 0, 'psi_avg10_pct': {'memory': None}}
    monkeypatch.setattr(compute, 'host', lambda: value)
    monkeypatch.setattr(os, 'execvpe', lambda *_: pytest.fail('不应执行'))
    return value


def test_preview_does_not_emit_arguments_or_create_files(budget, tmp_path, capsys):
    report = tmp_path / 'profiles'
    args = ['compute', 'profile', '--tool', 'memray', '--output-dir', str(report), '--', __file__, 'private']
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert json.loads(output)['preview'] and 'private' not in output
    assert not report.exists()


@pytest.mark.parametrize('key,value', [('available_bytes', 1024), ('swap_used_pct', 91),
                                       ('psi_avg10_pct', {'memory': 10}), ('cpu_budget', 1)])
def test_pressure_or_parent_refuses_execution(budget, key, value):
    budget[key] = value
    with pytest.raises(SystemExit) as failure:
        cli.main(['compute', 'run', '--threads', '2', '--apply', '--', 'false'])
    assert failure.value.code == 2


def test_no_shell_and_original_env_intact(budget, monkeypatch):
    seen = []
    monkeypatch.setattr(os, 'execvpe', lambda *args: seen.append(args))
    before = dict(os.environ)
    cli.main(['compute', 'run', '--threads', '4', '--workers', '4', '--apply', '--',
              sys.executable, '-c', 'print("a;b")'])
    name, args, env = seen[0]
    assert name == sys.executable and args[1:] == ['-c', 'print("a;b")']
    assert env['OPENBLAS_NUM_THREADS'] == '1' and dict(os.environ) == before


def test_profile_refuses_existing_directory(budget, tmp_path):
    assert cli.main(['compute', 'profile', '--apply', '--tool', 'scalene',
                     '--output-dir', str(tmp_path), '--', __file__]) == 1


def test_benchmark_wrong_answer_is_fatal():
    from machinepilot.compute_bench import measure
    with pytest.raises(ValueError, match='不等'):
        measure(lambda: 0, 1, 100)
