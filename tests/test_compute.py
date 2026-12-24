from __future__ import annotations

import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from praxismesh import cli, compute
from praxismesh.compute import (
    ComputeRequest,
    admit,
    host_status,
    run,
    thread_environment,
)
from praxismesh.sdk import Platform


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(tmp_path / 'pool'))
    for key in ('CQ_BATCH_ADMISSION_FD', 'CQ_BATCH_ADMISSION_PATH', 'OMP_NUM_THREADS'):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setattr(compute, '_host_resources', resources)


def resources():
    return {
        "mem_available_mb": 8192,
        "swap_used_pct": 0,
        "load_1m": 0,
        "cpu_busy_units": 0,
        "cpu_busy_scope": "pool",
        "nproc": 8,
    }


def test_thread_environment_is_bounded():
    env = thread_environment(3)
    assert env["OMP_NUM_THREADS"] == "3"
    assert env["OPENBLAS_NUM_THREADS"] == "3"
    with pytest.raises(ValueError):
        thread_environment(0)


def test_compute_run_uses_existing_lease_and_restores_environment(tmp_path: Path):
    result = run(
        lambda: ("ok", os.environ["OMP_NUM_THREADS"]),
        ComputeRequest(cpu=1, memory_mb=256, timeout=1),
        state_dir=tmp_path,
        resource_reader=resources,
    )
    assert result == ("ok", "1")
    assert not list(tmp_path.glob("*.lease"))
    assert "OMP_NUM_THREADS" not in os.environ


def test_admission_exposes_allocation(tmp_path: Path):
    with admit(
        ComputeRequest(cpu=1, memory_mb=256, timeout=1, label="test"),
        state_dir=tmp_path,
        resource_reader=resources,
    ) as allocation:
        assert allocation.cpu == 1
        assert allocation.memory_mb == 256
        assert allocation.cpu_ids
        assert allocation.to_dict()["thread_environment"]["NUMBA_NUM_THREADS"] == "1"


def test_status_is_read_only_for_missing_directory(tmp_path: Path):
    state = tmp_path / "not-created"
    result = host_status(state_dir=state)
    assert not state.exists()
    assert result["active_leases"] == []


@pytest.mark.parametrize('change', [{'cpu': 0}, {'minimum_cpu': 2}, {'timeout': float('nan')},
                                    {'timeout': float('inf')}, {'timeout': True}, {'minimum_memory_mb': 257}])
def test_invalid_request(change):
    with pytest.raises(ValueError):
        ComputeRequest(**({'cpu': 1, 'memory_mb': 256} | change))


@pytest.mark.parametrize('change', [{'memory_pressure_full_avg10': 10}, {'swap_used_pct': 91},
                                   {'mem_available_mb': 2048}, {'mem_available_mb': None}])
def test_pressure_never_calls_operation(change):
    with pytest.raises((compute.AdmissionBusy, compute.AdmissionError)):
        run(lambda: pytest.fail('不应运行'), ComputeRequest(1, 256), resource_reader=lambda: resources() | change)


def test_borrow_no_upgrade_no_leak_on_exception(tmp_path, monkeypatch):
    monkeypatch.setenv('OMP_NUM_THREADS', '4,2')
    before = os.sched_getaffinity(0)
    with pytest.raises(LookupError), admit(ComputeRequest(1, 256)) as parent:
        with admit(ComputeRequest(1, 256)) as child:
            assert child.pass_fds == parent.pass_fds
            assert len(list((tmp_path / 'pool').glob('*.lease'))) == 1
        with pytest.raises(compute.AdmissionError), admit(ComputeRequest(2, 256)):
            pytest.fail('不能超过父租约')
        raise LookupError
    assert os.environ['OMP_NUM_THREADS'] == '4,2'
    assert os.sched_getaffinity(0) == before
    assert not list((tmp_path / 'pool').glob('*.lease'))
    assert 'CQ_BATCH_ADMISSION_FD' not in os.environ


def test_affinity_failure_rolls_back_inside_allocation_lock(tmp_path, monkeypatch):
    def unavailable(pid, ids):
        raise OSError('fixture affinity failure')

    with monkeypatch.context() as patch:
        patch.setattr(os, 'sched_setaffinity', unavailable)
        with pytest.raises(compute.AdmissionError, match='affinity'), compute.process_budget(ComputeRequest(1, 256)):
            pytest.fail('亲和性失败不允许启动')
    assert not list((tmp_path / 'pool').glob('*.lease'))
    with compute.process_budget(ComputeRequest(1, 256)) as budget:
        assert budget.allocation.cpu == 1


def test_pending_process_reserves_full_memory_and_excludes_callback(tmp_path):
    from praxismesh.resource_budget import snapshot

    before = os.sched_getaffinity(0)
    request = ComputeRequest(1, 256)
    with compute.process_budget(request) as budget:
        state = snapshot(tmp_path / 'pool', resources)
        assert state['active_leases'][0]['pending_child']
        assert state['capacity']['committed']['memory_hole_mb'] == 256
        assert budget.env['OMP_NUM_THREADS'] == '1' and 'OMP_NUM_THREADS' not in os.environ
        assert not budget.allocation.pass_fds
        with pytest.raises(compute.AdmissionBusy), admit(request):
            pytest.fail('进程内回调不应重复计量正在运行的子树')
    assert os.sched_getaffinity(0) == before
    assert not list((tmp_path / 'pool').glob('*.lease'))


def test_parent_lease_is_not_lent_twice_or_exported_to_runtime(tmp_path):
    request = ComputeRequest(1, 256)

    def other_thread():
        with compute.process_budget(request):
            pytest.fail('其他线程不能重复借用同一个父租约')

    with admit(ComputeRequest(1, 512)) as parent, ThreadPoolExecutor(1) as worker:
        with pytest.raises(compute.AdmissionBusy):
            worker.submit(other_thread).result(timeout=2)
        with pytest.raises(compute.AdmissionError), compute.process_budget(
            ComputeRequest(1, 512, minimum_memory_mb=512)
        ):
            pytest.fail('不能提高父租约最低承诺')
        with compute.process_budget(request) as runtime:
            assert not runtime.allocation.pass_fds
            assert 'CQ_BATCH_ADMISSION_FD' not in runtime.env and 'CQ_BATCH_ADMISSION_PATH' not in runtime.env
            assert os.environ['CQ_BATCH_ADMISSION_FD'] == str(parent.pass_fds[0])
        with compute.process_budget(request, pass_lease=True) as mach:
            assert mach.allocation.pass_fds == parent.pass_fds
            assert len(list((tmp_path / 'pool').glob('*.lease'))) == 1
    assert not list((tmp_path / 'pool').glob('*.lease'))


def test_program_persists_compute_and_error(tmp_path):
    source = tmp_path / 'source'
    source.mkdir()
    with Platform(tmp_path / 'state') as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, 'calculate', acceptance=['verify result'])
        request = ComputeRequest(1, 256)
        result = api.compute(task.id, 'sum', lambda: {'sum': sum(range(7))}, request)
        assert result.result['output'] == {'sum': 21}
        assert api.tasks.get_run(result.id).result['compute']['cpu'] == 1
        assert api.tasks.get(task.id).status == 'awaiting_acceptance'
        assert any(e['kind'] == 'program.completed' and e['run_id'] == result.id
                   for e in api.events(workspace.id, task_id=task.id))
        task = api.tasks.create(workspace.id, 'fail', acceptance=['retain failure'])
        with pytest.raises(ZeroDivisionError):
            api.compute(task.id, 'divide', lambda: 1 / 0, request)
        assert api.tasks.runs(task.id)[0].status == 'failed'
        assert not list((tmp_path / 'pool').glob('*.lease'))


def test_machinepilot_cli_passes_one_fd_and_real_exit_code(tmp_path, monkeypatch, capfd):
    mach = tmp_path / 'mach'
    mach.write_text(f'#!{sys.executable}\n' + '''import os,sys,json
path = os.environ.get('CQ_BATCH_ADMISSION_PATH')
if path:
    assert os.fstat(int(os.environ['CQ_BATCH_ADMISSION_FD'])).st_ino == os.stat(path).st_ino
print(json.dumps([sys.argv[1:], bool(path)]))
sys.exit(7 if path else 0)
''')
    mach.chmod(0o700)
    monkeypatch.setenv('PATH', str(tmp_path))
    args = ['--data-home', str(tmp_path / 'state'), 'compute']
    assert cli.main(args + ['status']) == 0
    assert not (tmp_path / 'state').exists() and not (tmp_path / 'pool').exists()
    capfd.readouterr()
    assert cli.main(args + ['run', '--', 'no-shell;']) == 0
    preview, active = json.loads(capfd.readouterr().out)
    assert not active and '--apply' not in preview and preview[-1] == 'no-shell;'
    assert not (tmp_path / 'pool').exists()
    assert cli.main(args + ['run', '--apply', '--', 'no-shell;']) == 7
    command, active = json.loads(capfd.readouterr().out)
    assert active and command[-3:] == ['--apply', '--', 'no-shell;']
    assert not list((tmp_path / 'pool').glob('*.lease'))
