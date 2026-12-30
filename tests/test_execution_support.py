"""独立资源池/有界输出库的迁移契约；不占用宿主真实资源池。"""
import fcntl
import io
import json
from pathlib import Path

import pytest

from praxismesh import resource_budget as budget
from praxismesh.process_output import BoundedLog


def test_resource_state_location_is_explicit_or_new_platform_owned(tmp_path, monkeypatch):
    monkeypatch.delenv('PRAXISMESH_RESOURCE_STATE_DIR', raising=False)
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    assert budget.default_state_dir() == tmp_path / 'praxismesh/resource_budget'
    assert not (tmp_path / 'praxismesh').exists()
    transitional = tmp_path / 'existing-pool'
    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(transitional))
    assert budget.default_state_dir() == transitional
    assert not transitional.exists()
    monkeypatch.delenv('PRAXISMESH_RESOURCE_STATE_DIR')
    monkeypatch.delenv('XDG_RUNTIME_DIR')
    monkeypatch.setenv('PRAXISMESH_DATA_HOME', str(tmp_path / 'data'))
    assert budget.default_state_dir() == tmp_path / 'data/resource_budget'


def _resources():
    return dict(mem_available_mb=8192, swap_used_pct=0, load_1m=0,
                cpu_busy_units=0, cpu_busy_scope='pool', nproc=2,
                memory_pressure_full_avg10=0, io_pressure_full_avg10=0)


def test_snapshot_keeps_existing_locked_lease_visible_without_creating_new_pool(tmp_path, monkeypatch):
    monkeypatch.setattr(budget, '_effective_cpu_ids', lambda: ({0, 1}, 2))
    monkeypatch.setattr(budget, '_cgroup_memory_available_mb', lambda: None)
    absent = tmp_path / 'absent'
    assert budget.snapshot(absent, _resources)['active_leases'] == []
    assert not absent.exists()
    lease = tmp_path / 'existing.lease'
    # 合成的相同 flock/JSON 协议；新库必须消费旧持有者而非另建空池。
    with lease.open('w+') as handle:
        json.dump({'cpu': 1, 'memory_mb': 512, 'cpu_ids': [0], 'pid': 999999,
                   'start_time': 'fixture-start', 'label': 'synthetic-holder'}, handle)
        handle.flush()
        fcntl.flock(handle, fcntl.LOCK_EX)
        snapshot = budget.snapshot(tmp_path, _resources)
        assert len(snapshot['active_leases']) == 1
        assert snapshot['budget']['reserved_cpu'] == 1
        assert snapshot['budget']['reserved_memory_mb'] == 512
    assert budget.snapshot(tmp_path, _resources)['active_leases'] == []


def test_proc_cpu_totals_counts_aggregate_and_noncontiguous_cpu_rows(monkeypatch):
    stat = "\n".join([
        "cpu  10 20 30 40 5 6 7 8 9 10",
        "cpu0 1 2 3 4 0 1 1 0 0 0",
        "cpu2 5 6 7 8 1 2 3 0 0 0",
    ])
    monkeypatch.setattr(Path, 'read_text', lambda *args, **kwargs: stat)

    assert budget._read_proc_cpu_totals() == (31, 44, 2)
    assert budget._read_proc_cpu_totals({2}) == (23, 32, 1)

    stat = stat.splitlines()[0]
    assert budget._read_proc_cpu_totals() == (81, 126, 1)


def test_cpu_busy_counter_uses_non_iowait_delta_and_keeps_nonzero_on_fast_read(monkeypatch):
    budget._CPU_BUSY_CACHE.clear()
    readings = iter([(10, 100, 2), (30, 140, 2), (30, 140, 2)])
    monkeypatch.setattr(budget, '_read_proc_cpu_totals', lambda ids: next(readings))
    monkeypatch.setattr(budget.time, 'sleep', lambda seconds: None)
    assert budget.cpu_busy_units() == 1.0
    assert budget.cpu_busy_units() == 1.0
    budget._CPU_BUSY_CACHE.clear()


def test_psi_unknown_remains_unknown(monkeypatch):
    monkeypatch.setattr(Path, 'read_text', lambda *args, **kwargs: 'full avg10=nan avg60=0')
    assert budget._read_psi_full_avg10('memory') is None
    monkeypatch.setattr(Path, 'read_text', lambda *args, **kwargs: 'full avg10=2.5 avg60=0')
    assert budget._read_psi_full_avg10('io') == 2.5


def test_bounded_log_preserves_cumulative_limit_and_failure():
    sink = io.BytesIO()
    log = BoundedLog(sink, limit_bytes=5)
    assert log.write(b'abc') == 3
    assert log.write(b'def') == 2
    assert sink.getvalue() == b'abcde'
    assert log.receipt()['status'] == 'OUTPUT_LIMIT'
    assert log.write(b'ignored') == 0
    assert log.receipt()['observed_bytes'] == 13
    assert log.receipt()['complete'] is False
    with pytest.raises(ValueError):
        BoundedLog(io.BytesIO(), limit_bytes=0)
