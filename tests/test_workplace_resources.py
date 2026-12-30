from concurrent.futures import ThreadPoolExecutor
import time

from praxismesh import workplace_resources


def _snapshot(value=1):
    return {
        "host": {
            "cpu_busy_units": value,
            "effective_cpu": 2,
            "mem_available_mb": 4096,
            "swap_used_pct": 0,
            "load_1m": 0.25,
            "memory_pressure_full_avg10": 1.0,
            "io_pressure_full_avg10": 2.0,
        },
        "units": {"cpu_available_units": 2, "memory_available_units": 16},
        "budget": {"status": "OK"},
        "errors": [],
    }


def test_observe_reuses_a_fresh_sample(tmp_path, monkeypatch):
    calls = 0

    def sample(_root):
        nonlocal calls
        calls += 1
        return _snapshot(calls)

    monkeypatch.setattr(workplace_resources.resource_budget, "snapshot", sample)
    first = workplace_resources.observe(state_dir=tmp_path)
    second = workplace_resources.observe(state_dir=tmp_path)

    assert first["status"] == second["status"] == "fresh"
    assert first["resources"] == second["resources"]
    assert calls == 1
    assert set(first) == {"status", "sampled_at", "age_seconds", "resources"}


def test_observe_serializes_concurrent_refreshes(tmp_path, monkeypatch):
    calls = 0

    def sample(_root):
        nonlocal calls
        calls += 1
        time.sleep(0.03)
        return _snapshot()

    monkeypatch.setattr(workplace_resources.resource_budget, "snapshot", sample)
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda _: workplace_resources.observe(state_dir=tmp_path), range(8)))

    assert calls == 1
    assert all(result["status"] == "fresh" for result in results)


def test_observe_isolates_domains_and_returns_stale_on_refresh_failure(tmp_path, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(workplace_resources.time, "time", lambda: clock[0])
    monkeypatch.setattr(workplace_resources, "_resource_domain", lambda: "domain-a")
    monkeypatch.setattr(workplace_resources.resource_budget, "snapshot", lambda _root: _snapshot(1))
    fresh = workplace_resources.observe(state_dir=tmp_path)

    monkeypatch.setattr(workplace_resources.resource_budget, "snapshot",
                        lambda _root: (_ for _ in ()).throw(OSError("broken")))
    clock[0] = 100.0 + workplace_resources.CACHE_TTL_SECONDS + 1
    stale = workplace_resources.observe(state_dir=tmp_path)
    assert fresh["status"] == "fresh"
    assert stale["status"] == "stale"
    assert stale["resources"] == fresh["resources"]

    monkeypatch.setattr(workplace_resources, "_resource_domain", lambda: "domain-b")
    unavailable = workplace_resources.observe(state_dir=tmp_path)
    assert unavailable["status"] == "unavailable"
    assert unavailable["sampled_at"] is None
    assert unavailable["resources"] == {}


def test_unlimited_terminal_scopes_share_but_finite_ancestors_do_not(tmp_path, monkeypatch):
    scope = tmp_path / 'first'
    monkeypatch.setattr(workplace_resources.resource_budget, '_cgroup_paths',
                        lambda kind: [scope / (kind + '.max'), tmp_path / (kind + '.max')])
    for name in ('first', 'second'):
        folder = tmp_path / name
        folder.mkdir()
        (folder / 'memory.max').write_text('max')
        (folder / 'cpu.max').write_text('max 100000')
    domain = workplace_resources._resource_domain
    unrestricted = domain()
    scope = tmp_path / 'second'
    assert domain() == unrestricted
    (tmp_path / 'cpu.max').write_text('100000 100000')
    assert domain() != unrestricted
    (scope / 'memory.max').write_text('1048576')
    limited = domain()
    scope = tmp_path / 'first'
    (scope / 'memory.max').write_text('1048576')
    assert domain() != limited


def test_cross_process_cache_corruption_and_watch(tmp_path, monkeypatch):
    import json
    import os
    import subprocess
    import sys

    monkeypatch.setenv('PRAXISMESH_RESOURCE_STATE_DIR', str(tmp_path))
    cmd = [sys.executable, '-m', 'praxismesh', 'compute', 'observe']
    first, second = [subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True) for _ in range(2)]
    samples = [json.loads(p.communicate(timeout=12)[0]) for p in (first, second)]
    assert first.returncode == second.returncode == 0
    assert samples[0]['sampled_at'] == samples[1]['sampled_at']
    assert 'active_leases' not in json.dumps(samples)
    path, = (tmp_path / 'observations').glob('*.json')
    assert os.stat(path).st_mode & 0o077 == 0
    path.write_text('{bad')
    waits = []
    monkeypatch.setattr(workplace_resources.time, 'sleep', waits.append)
    monkeypatch.setattr(workplace_resources.resource_budget, 'snapshot', lambda _: _snapshot())
    stream = workplace_resources.watch(True)
    assert next(stream)['status'] == 'fresh'
    path.write_text(json.dumps(dict(sampled_at=time.time() + 600, resources={'cpu': {}})))
    assert next(stream)['resources']['cpu']['effective_cpu'] == 2
    assert waits == [30]
