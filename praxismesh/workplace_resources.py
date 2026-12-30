"""Short-lived observations, never a substitute for compute admission."""
from __future__ import annotations

import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time

from . import resource_budget

CACHE_TTL_SECONDS = 15


def _resource_domain():
    # Use the same hierarchy as admission, including stricter parent limits.
    # Terminal scopes often differ even with identical unrestricted resources.
    # Keep the accounting domain of *finite* ancestors (memory.current is local).
    identity = [Path('/proc/sys/kernel/random/boot_id').read_text(),
                os.stat('/sys/fs/cgroup').st_ino, sorted(os.sched_getaffinity(0))]
    for kind in ('cpu', 'memory'):
        for path in resource_budget._cgroup_paths(kind):
            try:
                limit = path.read_text().strip()
            except FileNotFoundError:
                continue
            if not limit.startswith('max'):
                identity.append((str(path), path.stat().st_ino, limit))
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:32]


def _sample(root):
    snapshot = resource_budget.snapshot(root)
    if snapshot['errors']:
        raise RuntimeError('资源读取失败')
    host, units = snapshot['host'], snapshot['units']
    return {
        'cpu': {'busy_units': host['cpu_busy_units'], 'effective_cpu': host['effective_cpu'],
                'available_units': units['cpu_available_units']},
        'memory': {'available_mb': host['mem_available_mb'], 'available_units': units['memory_available_units']},
        'swap': {'used_pct': host['swap_used_pct']}, 'load': {'1m': host['load_1m']},
        'psi': {'memory_full_avg10': host.get('memory_pressure_full_avg10'),
                'io_full_avg10': host.get('io_pressure_full_avg10')},
        'state_disk': {'free_bytes': shutil.disk_usage(root).free},
        'budget': snapshot['budget'],
    }


def _cached(path):
    try:
        data = json.loads(path.read_text())
        age = time.time() - data['sampled_at']
        if age >= 0 and isinstance(data['resources'], dict) and 'cpu' in data['resources']:
            return dict(status='fresh' if age < CACHE_TTL_SECONDS else 'stale',
                        sampled_at=data['sampled_at'], age_seconds=age, resources=data['resources'])
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        pass
    return dict(status='unavailable', sampled_at=None, age_seconds=None, resources={})


def watch(continuous=False):
    while True:
        yield observe()
        if not continuous:
            return
        time.sleep(30)


def observe(*, state_dir=None) -> dict:
    """Share one observation per Linux resource domain, even across CLI processes."""
    root = Path(state_dir) if state_dir is not None else resource_budget.default_state_dir()
    cached = dict(status='unavailable', sampled_at=None, age_seconds=None, resources={})
    try:
        folder = root / 'observations'
        folder.mkdir(parents=True, exist_ok=True, mode=0o700)
        if folder.is_symlink() or folder.stat().st_uid != os.geteuid() or folder.stat().st_mode & 0o077:
            return cached
        path = folder / (_resource_domain() + '.json')
        fd = os.open(path.with_suffix('.lock'), os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, 'w') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            cached = _cached(path)
            if cached['status'] == 'fresh':
                return cached
            resources = _sample(root)
            stamp = time.time()
            with tempfile.NamedTemporaryFile('w', dir=folder, delete=False) as temp:
                try:
                    json.dump(dict(sampled_at=stamp, resources=resources), temp, allow_nan=False)
                    temp.flush()
                    os.replace(temp.name, path)
                finally:
                    Path(temp.name).unlink(missing_ok=True)
            return dict(status='fresh', sampled_at=stamp, age_seconds=0, resources=resources)
    except (OSError, ValueError, RuntimeError):
        return cached
