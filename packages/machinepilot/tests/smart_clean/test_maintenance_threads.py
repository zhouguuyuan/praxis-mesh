"""仅在合成仓库核对维护服务的 Git 引用检索，不运行维护命令。"""
import os
import shlex
import subprocess
import tempfile
from pathlib import Path


DROP_IN = Path(__file__).resolve().parents[2] / 'examples/systemd/63-machinepilot-maintenance-threads.conf'


def test_maintenance_grep_keeps_fresh_references():
    options = {}
    for line in DROP_IN.read_text().splitlines():
        if line.startswith('Environment='):
            for assignment in shlex.split(line.removeprefix('Environment=')):
                key, value = assignment.split('=', 1)
                options[key] = value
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
        for value in ('first', 'next', ''):
            source.write_text(f'runs/{value}\n')
            original = git(*args, check=False)
            tuned = git(*args, overrides=options, check=False)
            assert tuned.returncode == original.returncode == (0 if value else 1)
            assert tuned.stdout == original.stdout
            assert tuned.stdout.count(b'runs/') == int(bool(value))
            if value:
                assert tuned.stdout.endswith(f'runs/{value}\n'.encode())
