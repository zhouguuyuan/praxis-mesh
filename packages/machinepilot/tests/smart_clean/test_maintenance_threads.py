"""只核对维护服务的运行环境和合成仓库，不运行维护命令。"""
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path
from unittest import SkipTest


EXAMPLES = Path(__file__).resolve().parents[2] / 'examples/systemd'
THREADS = EXAMPLES / '63-machinepilot-maintenance-threads.conf'
ALLOCATOR = EXAMPLES / '64-machinepilot-maintenance-allocator.conf'


def environment(*files):
    options = {}
    for path in files:
        for line in path.read_text().splitlines():
            if line.startswith('Environment='):
                for assignment in shlex.split(line.removeprefix('Environment=')):
                    key, value = assignment.split('=', 1)
                    assert key not in options
                    options[key] = value
    return options


def test_maintenance_allocator_threshold():
    options = environment(ALLOCATOR)
    assert options == {'MALLOC_MMAP_THRESHOLD_': '262144'}
    loader = shutil.which('ld.so')
    if not loader:
        raise SkipTest('需要支持 --list-tunables 的 glibc 加载器')
    result = subprocess.run([loader, '--list-tunables'], env=options, capture_output=True, text=True,
                            timeout=5, check=True)
    value = next(line.split()[1] for line in result.stdout.splitlines() if line.startswith('glibc.malloc.mmap_threshold:'))
    assert int(value, 0) == 256 * 1024


def test_maintenance_grep_keeps_fresh_references():
    options = environment(THREADS, ALLOCATOR)
    with tempfile.TemporaryDirectory(dir='/tmp') as work:
        root = Path(work)
        env = {'PATH': os.environ['PATH'], 'HOME': work, 'LC_ALL': 'C'}

        def git(*args, overrides=None, check=True):
            return subprocess.run(['git', *args], cwd=root, env={**env, **(overrides or {})},
                                  capture_output=True, check=check, timeout=10)

        git('init', '-q')
        source = root / '清单.md'
        source.write_text('runs/first\n')
        (root / 'binary.txt').write_bytes(b'\x00runs/hidden\n')
        git('add', '--', source.name, 'binary.txt')
        assert git('config', '--get', 'grep.threads', overrides=options).stdout.strip() == b'2'
        args = ('grep', '-I', '-o', '-E', 'runs/[A-Za-z0-9_.-]+', '--', '*.md', '*.txt')
        for value, repeats in [('first', 1), ('next', 32768), ('', 1)]:
            source.write_text(f'runs/{value}\n' * repeats)
            original = git(*args, check=False)
            tuned = git(*args, overrides=options, check=False)
            assert tuned.returncode == original.returncode == (0 if value else 1)
            assert tuned.stdout == original.stdout
            assert tuned.stdout.count(b'runs/') == (repeats if value else 0)
            if value:
                assert tuned.stdout.endswith(f'runs/{value}\n'.encode())
