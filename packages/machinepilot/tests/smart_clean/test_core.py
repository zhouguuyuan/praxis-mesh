"""隔离临时 HOME；不触碰真实会话。"""
import copy
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean') / 'src'))
from tc import config, engine, runner, enroll

EMPTY = {'refs': set(), 'sessions': set(), 'commands': []}


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp')
        self.home = Path(self.tmp.name)
        self.patches = [patch.object(config, 'HOME', self.home), patch.object(engine, 'HOME', self.home),
                        patch.object(config, 'STATE', self.home / 'state')]
        for p in self.patches:
            p.start()
        self.root = self.home / 'cache'
        self.root.mkdir()
        self.policy = dict(id='test', name='测试', kind='directory', root=str(self.root),
                           enabled=False, retention_days=7)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def old(self, path, days=30):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text('fixture')
        at = time.time() - days * 86400
        os.utime(path, (at, at))
        return path

    def test_closed_schema_and_duplicates(self):
        for text in ('{"x":1,"x":2}', '{"n":NaN}'):
            with self.assertRaises(ValueError):
                config.parse(text)
        for change in ({'shell': 'rm'}, {'enabled': 1}, {'retention_days': -1}, {'retention_days': float('nan')}):
            with self.assertRaises(ValueError):
                config.validate_policy(dict(self.policy, **change))

    def test_roots_overlap_symlink_and_protected(self):
        link = self.home / 'linked'
        link.symlink_to(self.root, target_is_directory=True)
        for root in (self.home, link, self.home / '.claude/projects', self.home / 'x/LocalHistory'):
            with self.assertRaises(ValueError):
                config.validate_policy(dict(self.policy, root=str(root)))
        with self.assertRaises(ValueError):
            config.validate({'version': 1, 'policies': [dict(self.policy, enabled=True),
                dict(self.policy, id='nested', root=str(self.root / 'nested'), enabled=True)]})

    def test_proposals_never_enable_or_expand(self):
        for change in ({'enabled': True}, {'root': str(self.home / 'other')}, {'kind': 'system'}, {'shell': 'rm'}):
            with self.assertRaises(ValueError):
                enroll.accept_proposal(dict(self.policy, **change), self.root)
        self.assertFalse(enroll.accept_proposal(dict(self.policy, root='__ROOT__'), self.root)['enabled'])

    def test_real_tmpfiles_preview_and_apply(self):
        old = self.old(self.root / 'old.log')
        fresh = self.old(self.root / 'new.log', days=0)
        memory = self.old(self.root / 'memory/keep.log')
        history = self.old(self.root / 'LocalHistory/keep.log')
        opened = self.old(self.root / 'open.log')
        outside = self.old(self.home / 'outside.log')
        sensitive = [self.old(self.root / name) for name in ('Cookies', 'state.db', 'state.db-wal', 'private.key', '.env.local', 'backup/only.log')]
        (self.root / 'link').symlink_to(outside)
        text, _ = runner.native_config(self.policy, dict(EMPTY, refs={str(opened)}))
        preview = runner.command(['/usr/bin/systemd-tmpfiles', '--user', '--clean', '--dry-run', '-'], input_text=text)
        self.assertEqual(preview['returncode'], 0, preview)
        self.assertTrue(old.exists())
        result = runner.command(['/usr/bin/systemd-tmpfiles', '--user', '--clean', '-'], input_text=text)
        self.assertEqual(result['returncode'], 0, result)
        self.assertFalse(old.exists(), result)
        for p in (fresh, memory, history, opened, outside, self.root / 'link', *sensitive):
            self.assertTrue(p.exists(), str(p))

    def test_sessions_group_newest_pinned_active_minimum(self):
        self.root = self.home / '.claude/projects'
        project = self.root / '-project'
        project.mkdir(parents=True)
        ids = ['00000000-0000-0000-0000-' + str(i).zfill(12) for i in range(8)]
        for i, sid in enumerate(ids):
            self.old(project / (sid + '.jsonl'), days=50-i)
        self.old(project / ids[0] / 'subagents/a.jsonl', days=0)
        policy = dict(self.policy, kind='claude_sessions', root=str(self.root), min_keep=3,
                      pinned_sessions=[ids[2]])
        candidates, _ = engine.collect(policy, context=dict(EMPTY, sessions={ids[1]}))
        labels = {c.roots[0].stem for c in candidates}
        self.assertEqual(labels, {ids[3], ids[4], ids[5]})
        self.assertTrue((project / ids[0] / 'subagents/a.jsonl').exists())

    def test_change_after_preview_and_new_file(self):
        p = self.old(self.root / 'session/a.jsonl')
        candidate = engine.tree([p.parent], budget=[100, time.monotonic()+5])
        p.write_text('changed')
        with self.assertRaises(engine.Blocked):
            engine.remove_candidate(candidate, EMPTY)
        self.assertTrue(p.exists())
        candidate = engine.tree([p.parent], budget=[100, time.monotonic()+5])
        self.old(p.parent / 'new.jsonl', 0)
        with self.assertRaises(engine.Blocked):
            engine.remove_candidate(candidate, EMPTY)
        self.assertTrue(p.exists())

    def test_open_reference_and_exclusive_lock(self):
        p = self.old(self.root / 'a.log')
        candidate = engine.tree([p], budget=[100, time.monotonic()+5])
        with self.assertRaises(engine.Blocked):
            engine.remove_candidate(candidate, dict(EMPTY, refs={str(p)}))
        with runner.exclusive():
            with self.assertRaises(engine.Blocked):
                with runner.exclusive():
                    pass

    def test_ide_guard_not_project_path_substring(self):
        self.assertFalse(engine.ide_running(dict(EMPTY, commands=[('python', '/home/user/PycharmProjects/app/run.py')])))
        self.assertTrue(engine.ide_running(dict(EMPTY, commands=[('java', '/opt/pycharm/jbr/bin/java -classpath idea.jar')])))

    def test_output_link_protected_but_read_failure_blocks(self):
        root = self.home / '.claude/AgentOS/tmp'
        tasks = root / ('claude-' + str(os.getuid())) / '-project' / '00000000-0000-0000-0000-000000000001' / 'tasks'
        real = self.old(tasks / 'real.output')
        (tasks / 'link.output').symlink_to(real)
        policy = dict(self.policy, kind='claude_outputs', root=str(root))
        candidates, skipped = engine.collect(policy, context=EMPTY)
        self.assertEqual(len(candidates), 1)
        self.assertEqual(len(skipped), 1)
        with patch.object(engine, 'tree', side_effect=PermissionError('fixture denial')):
            with self.assertRaises(engine.Blocked):
                engine.collect(policy, context=EMPTY)

    def test_praxismesh_output_root_migration_keeps_exact_scope_and_active_protection(self):
        for relative in ('.claude/AgentOS/tmp', '.local/share/praxismesh/tmp'):
            root = self.home / relative
            root.mkdir(parents=True)
            policy = dict(self.policy, kind='claude_outputs', root=str(root))
            self.assertEqual(config.validate_policy(policy)['root'], str(root))
            proposal = enroll.inspect(root)
            self.assertEqual(proposal['proposal']['kind'], 'claude_outputs')
            self.assertFalse(proposal['proposal']['enabled'])
        root = self.home / '.local/share/praxismesh/tmp'
        tasks = root / ('claude-' + str(os.getuid())) / '-project' / '00000000-0000-0000-0000-000000000001/tasks'
        protected = self.old(tasks / 'active.output')
        disposable = self.old(tasks / 'completed.output')
        unrelated = self.old(root / 'business-result.output')
        policy = dict(self.policy, kind='claude_outputs', root=str(root))
        candidates, _ = engine.collect(policy, context=dict(EMPTY, refs={str(protected)}))
        self.assertEqual({c.roots[0] for c in candidates}, {disposable})
        self.assertTrue(protected.exists())
        self.assertTrue(unrelated.exists())
        for relative in ('.local/share/praxismesh', '.local/share/other/tmp', '.claude'):
            with self.assertRaises(ValueError):
                config.validate_policy(dict(policy, root=str(self.home / relative)))

    def test_system_status_never_claims_reclaim_from_marker(self):
        policy=dict(id='syslog',name='syslog',kind='system',enabled=False,action='syslog')
        with patch.object(runner,'system_install_state',side_effect=[False,True]):
            result=runner.perform(policy,False)
            self.assertEqual(result['status'],'needs_admin')
            self.assertIn('未执行系统回收',result['output'])
            result=runner.perform(policy,False)
            self.assertEqual(result['status'],'managed_native')
            self.assertIn('不是本次回收成功',result['output'])

    def test_command_bounded_output_and_failure(self):
        r = runner.command(['/usr/bin/python3', '-I', '-c', 'print("x"*1000000);raise SystemExit(7)'])
        self.assertEqual(r['returncode'], 7)
        self.assertTrue(r['output_truncated'])
        self.assertLessEqual(len(r['output']), 16000)


if __name__ == '__main__':
    unittest.main()
