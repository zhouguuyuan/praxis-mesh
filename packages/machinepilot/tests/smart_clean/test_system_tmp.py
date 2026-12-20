"""system_tmp：只清当前用户拥有、超期且无活动引用的顶层条目。"""
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean') / 'src'))
from tc import config, deploy, engine

EMPTY = {'refs': set(), 'sessions': set(), 'commands': []}


def aged(path, days):
    at = time.time() - days * 86400
    for item in [path, *path.rglob('*')]:
        os.utime(item, (at, at), follow_symlinks=False)


class SystemTmpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp')
        self.root = Path(self.tmp.name)
        self.patch = patch.object(config, 'SYSTEM_TMP_ROOTS', {str(self.root)})
        self.patch.start()
        self.policy = {'id': 'system-tmp', 'name': 'tmp', 'kind': 'system_tmp', 'root': str(self.root),
                       'enabled': False, 'retention_days': 3}

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_only_old_unreferenced_unprotected_entries(self):
        old = self.root / 'old-build'
        (old / 'sub').mkdir(parents=True)
        (old / 'sub/a.txt').write_text('x')
        fresh = self.root / 'fresh'
        fresh.mkdir()
        busy = self.root / 'busy'
        busy.mkdir()
        clone = self.root / 'clone'
        subprocess.run(['git', 'init', '-q', str(clone)], check=True)
        work = self.root / 'work'
        subprocess.run(['git', 'init', '-q', str(work)], check=True)
        (work / 'unpushed.txt').write_text('x')
        venv = self.root / 'venv-old'
        (venv / 'lib').mkdir(parents=True)
        (venv / 'lib64').symlink_to(self.root / 'outside-target')
        secret = self.root / 'login'
        secret.mkdir()
        (secret / 'tokens.json').write_text('{}')
        lock = self.root / '.X0-lock'
        lock.write_text('123')
        for path in (old, busy, clone, work, venv, secret, lock):
            aged(path, 10)
        candidates, skipped = engine.collect(self.policy, context=dict(EMPTY, refs={str(busy / 'x')}))
        self.assertEqual(sorted(c.label for c in candidates), sorted([str(old), str(venv)]))
        self.assertTrue(any('tokens.json' in reason for reason in skipped))
        self.assertTrue(any('.X0-lock' in reason for reason in skipped))
        self.assertTrue(any(str(work) in reason for reason in skipped))
        for c in candidates:
            engine.remove_candidate(c, EMPTY)
        self.assertFalse(old.exists() or venv.exists())
        self.assertTrue(clone.exists() and fresh.exists() and busy.exists() and secret.exists() and lock.exists())

    def test_recent_root_is_not_walked_but_old_root_requires_full_check(self):
        fresh = self.root / 'fresh'
        fresh.mkdir()
        os.utime(fresh, (100, 100))
        mixed = self.root / 'mixed'
        mixed.mkdir()
        (mixed / 'recent').touch()
        os.utime(mixed, (1, 1))
        old = self.root / 'old'
        old.touch()
        os.utime(old, (1, 1))
        with patch.object(engine, 'tree', wraps=engine.tree) as scan:
            candidates, _ = engine.collect(self.policy, context=EMPTY, now=fresh.stat().st_mtime + 3 * 86400)
        self.assertEqual([call.args[0] for call in scan.call_args_list], [[mixed], [old]])
        self.assertEqual([c.roots for c in candidates], [[old]])

    def test_tmp_pending_entries_count_against_budget(self):
        root = self.root / 'wide'
        root.mkdir()
        (root / 'a').touch()
        (root / 'b').touch()
        item = engine.tree([root], budget=[3, float('inf')], volatile=True)
        self.assertEqual(len(item.records), 3)

        def entries(children):
            yield from children
            self.fail('发现超预算后不应继续枚举')

        with os.scandir(root) as children, patch.object(engine.os, 'scandir') as scan:
            scan.return_value.__enter__.return_value = entries(children)
            with self.assertRaisesRegex(engine.Blocked, '预算'):
                engine.tree([root], budget=[2, float('inf')], volatile=True)

    def test_nested_bind_mount_keeps_whole_entry(self):
        old = self.root / 'old build'
        (old / 'volume').mkdir(parents=True)
        aged(old, 10)
        target = str(old / 'volume').replace(' ', r'\040')
        with patch.object(Path, 'read_text', return_value=f'1 2 0:3 / {target} rw - tmpfs tmpfs rw'):
            candidates, skipped = engine.collect(self.policy, context=EMPTY)
        self.assertFalse(candidates)
        self.assertTrue(any(str(old) in reason for reason in skipped))

    def test_regular_policies_still_refuse_symlinks(self):
        root = self.root / 'cache'
        root.mkdir()
        (root / 'link').symlink_to(self.root)
        with self.assertRaises(engine.Protected):
            engine.tree([root], budget=[100, time.monotonic() + 10])

    def test_root_is_closed_set(self):
        with self.assertRaises(ValueError):
            config.validate_policy(dict(self.policy, root=str(Path.home())))
        with self.assertRaises(ValueError):
            config.validate_policy(dict(self.policy, retention_days=2.99))

    def test_cleanup_unit_shares_tmp_only_when_enabled(self):
        data = {'version': 1, 'policies': [dict(self.policy, enabled=True)]}
        text = deploy.cleanup_unit(data)
        self.assertNotIn('PrivateTmp', text)
        self.assertIn(str(self.root), text)
        self.assertIn('PrivateTmp=true', deploy.cleanup_unit({'version': 1, 'policies': [self.policy]}))
