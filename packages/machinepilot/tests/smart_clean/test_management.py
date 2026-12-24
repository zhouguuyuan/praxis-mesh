"""调度、部署回退和原生 unit 语法测试。"""
import copy
import importlib.util
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch
from datetime import datetime

sys.path.insert(0, str((Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean') / 'src'))
from tc import cli, config, deploy, management, runner


class ManagementTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir='/tmp')
        self.home = Path(self.tmp.name)
        self.units = self.home / '.config/systemd/user'
        self.units.mkdir(parents=True)
        self.registry = self.home / 'registry.json'
        self.state = self.home / 'state'
        self.p = dict(id='fixture', name='fixture', kind='directory', root=str(self.home/'cache'), enabled=False)
        (self.home/'cache').mkdir()
        self.data = {'version': 1, 'policies': [self.p]}
        self.patches = [patch.object(config, 'HOME', self.home), patch.object(config, 'STATE', self.state),
                        patch.object(config, 'CONFIG', self.registry), patch.object(deploy, 'UNIT_DIR', self.units)]
        for p in self.patches:
            p.start()
        config.save(self.data, self.registry)

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_enable_refresh_failure_restores_registry(self):
        (self.units/'mach-clean-deploy.service').write_text(deploy.MARKER)
        with patch.object(management, 'perform', return_value={'status':'success'}), patch.object(management, 'command', return_value={'returncode':1,'output':'test failure'}):
            with self.assertRaises(RuntimeError):
                management.change('fixture', enabled=True)
        self.assertFalse(config.load(self.registry)['policies'][0]['enabled'])

    def test_policy_edit_cannot_silently_change_fixed_action_or_domain_ttl(self):
        with self.assertRaisesRegex(ValueError,'固定动作'):
            management.change('fixture',replacement=dict(self.p,action='npm'))
        domain=self.home/'domain'
        entry=domain/'tools/scripts/project_cleanup.py'
        entry.parent.mkdir(parents=True)
        entry.write_text('# fixture')
        p=dict(id='domain',name='domain',kind='legacy_gc',enabled=False,root=str(domain),action='crypto-maintenance',retention_days=7)
        data={'version':1,'policies':[p]}
        config.save(data,self.registry)
        with self.assertRaisesRegex(ValueError,'领域保留期'):
            management.change('domain',replacement=dict(p,retention_days=30))
        self.assertEqual(config.load(self.registry),data)

    def test_interval_calendar_and_first_install(self):
        now = datetime(2026, 12, 6, 12, 18).timestamp()
        p = dict(self.p, interval_hours=24)
        s = {'latest':{},'enabled_since':{}}
        self.assertFalse(deploy.due(p, s, now))
        s['enabled_since']['fixture'] = now-86401
        self.assertTrue(deploy.due(p, s, now))
        p['calendar'] = 'six-hourly-17'
        self.assertTrue(deploy.due(p, s, now))
        s['latest']['fixture'] = {'at': now}
        self.assertFalse(deploy.due(p, s, now))

    def test_real_systemd_analyze(self):
        deploy.verify(deploy.units(self.data))

    def test_install_failure_restores_old_timer(self):
        self.data['policies'] = [dict(id='coop',name='coop',kind='legacy_gc',enabled=True,
                                     root=str(self.home), action='crypto-coop')]
        with patch.object(config, 'load', return_value=self.data), patch.object(deploy, 'verify'):
            calls=[]
            def fake(argv, **kwargs):
                calls.append(argv)
                if 'cat' in argv:
                    return {'returncode':0,'output':'[Service]\nType=oneshot\nExecStart=/bin/true --exec\nProtectSystem=strict\nReadWritePaths=/tmp/test\n', 'output_truncated':False}
                if 'is-enabled' in argv:
                    return {'returncode':0,'output':'enabled'}
                if 'is-active' in argv:
                    return {'returncode':3,'output':'inactive'}
                if 'enable' in argv and 'mach-clean-web.service' in argv:
                    return {'returncode':1,'output':'injected failure'}
                return {'returncode':0,'output':''}
            with patch.object(deploy, 'command', side_effect=fake):
                with self.assertRaises(RuntimeError):
                    deploy.install()
            self.assertFalse((self.units/'mach-clean-cleanup.timer').exists())
            self.assertTrue(any('enable' in cmd and 'crypto-quant-coop-gc.timer' in cmd for cmd in calls))

    def test_preview_unit_keeps_all_domain_arguments_and_sandbox(self):
        import shlex
        text='[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -I "/home/user/domain tool.py" --target maintenance --apply --tmp-days 7 --maintenance-domains tmp docs coop_diagnostics start runs --json\nProtectSystem=strict\nReadWritePaths=/home/user/runtime\n'
        preview=deploy.preview_unit(text)
        actual=shlex.split(next(line.split('=',1)[1] for line in preview.splitlines() if line.startswith('ExecStart=')))
        original=shlex.split(next(line.split('=',1)[1] for line in text.splitlines() if line.startswith('ExecStart=')))
        self.assertEqual(actual,[arg for arg in original if arg!='--apply'])
        self.assertIn('ProtectSystem=strict\nReadWritePaths=/home/user/runtime',preview)
        for broken in (text+'ExecStartPost=/bin/false\n',text+'ExecStart=/bin/true\n',text.replace('--apply','--dry-run'),text.replace('--json','$DYNAMIC')):
            with self.assertRaises(RuntimeError):
                deploy.preview_unit(broken)

    def test_legacy_preview_only_uses_owned_restricted_service(self):
        domain=self.home/'domain'
        entry=domain/'tools/scripts/project_cleanup.py'
        entry.parent.mkdir(parents=True)
        entry.write_text('# fixture; never executed')
        p=dict(id='domain',name='domain',kind='legacy_gc',enabled=True,root=str(domain),action='crypto-coop')
        preview=self.units/deploy.PREVIEW_NAMES['crypto-coop']
        with patch.object(runner,'command',return_value={'returncode':0,'output':''}) as call:
            self.assertEqual(runner.perform(p,False)['status'],'blocked')
            call.assert_not_called()
        preview.write_text(deploy.MARKER+'[Service]\n')
        with patch.object(runner,'command',return_value={'returncode':0,'output':''}) as call:
            self.assertEqual(runner.perform(p,False)['status'],'success')
            self.assertEqual(call.call_args.args[0],['/usr/bin/systemctl','--user','start','--wait',preview.name])

    def test_dispatch_fast_path_is_exact_and_keeps_lock(self):
        with patch.object(cli.argparse, 'ArgumentParser', side_effect=AssertionError), patch.object(cli, 'report') as report:
            self.assertEqual(cli.main(['dispatch']), 0)
            report.assert_called_once_with([])
            with runner.exclusive():
                self.assertEqual(cli.main(['dispatch']), 1)
                self.assertIn('不重入', report.call_args.args[0]['error'])
        for option, code in [('--help', 0), ('--apply', 2)]:
            with self.subTest(option=option), patch('sys.stdout'), patch('sys.stderr'), self.assertRaises(SystemExit) as exc:
                cli.main(['dispatch', option])
            self.assertEqual(exc.exception.code, code)

    def test_dispatch_retires_one_shot_only_after_success(self):
        self.p.update(enabled=True, one_shot=True)
        config.save(self.data, self.registry)
        for status, code in [('blocked', 1), ('success', 0)]:
            result = dict(id='fixture', mode='apply', status=status, at=time.time())

            def execute(policy, apply, result=result):
                self.assertEqual(policy, self.p)
                self.assertTrue(apply)
                return result

            with (patch.object(deploy, 'due', return_value=True), patch.object(cli, 'report'),
                  patch.object(cli, 'perform', side_effect=execute) as perform):
                self.assertEqual(cli.main(['dispatch']), code)
                perform.assert_called_once()
            self.assertEqual(runner.state()['last_apply']['fixture'], result['at'])
            self.assertEqual(config.load(self.registry)['policies'][0]['enabled'], status != 'success')

    def test_only_timer_lock_contention_without_request_is_deferred(self):
        with (patch.dict('os.environ', TRIGGER_UNIT='mach-clean-cleanup.timer'),
              patch.object(cli, 'report') as report, patch.object(cli, 'perform') as perform):
            with runner.exclusive():
                self.assertEqual(cli.main(['dispatch']), 0)
                self.assertEqual(report.call_args.args[0]['status'], 'deferred')
                self.assertFalse((self.state / 'results.json').exists())
                request = self.state / 'request.json'
                request.write_text('{}')
                self.assertEqual(cli.main(['dispatch']), 1)
                self.assertEqual(request.read_text(), '{}')
                request.unlink()
            with patch.object(management, 'consume_request', side_effect=BlockingIOError('I/O')):
                self.assertEqual(cli.main(['dispatch']), 1)
            perform.assert_not_called()

    def test_io_pressure_uses_only_valid_full_avg60(self):
        with patch.object(Path, 'read_text') as read:
            for field, expected in [('avg60=10.01', 10.01), ('avg60=0.00', 0.0), ('avg60=nan', None),
                                    ('avg60=101', None), ('avg60=?', None), ('total=30', None)]:
                read.return_value = f'some avg60=99.99\nfull avg10=96.00 {field} avg300=97.00\n'
                self.assertEqual(cli._io_full_avg60(), expected)
            read.side_effect = PermissionError()
            self.assertIsNone(cli._io_full_avg60())

    def test_timer_io_deferral_preserves_due_one_shot_until_recovery(self):
        self.p.update(enabled=True, one_shot=True)
        config.save(self.data, self.registry)
        initial = dict(latest={}, history=[], enabled_since={'fixture': 1})
        config.atomic_json(self.state / 'results.json', initial)
        result = dict(id='fixture', mode='apply', status='success', at=time.time())
        with (patch.dict('os.environ', TRIGGER_UNIT='mach-clean-cleanup.timer'),
              patch.object(cli, '_io_full_avg60', side_effect=[10.01, 10.0]) as sample,
              patch.object(cli, 'report') as report, patch.object(cli, 'perform', return_value=result) as perform):
            self.assertEqual(cli.main(['dispatch']), 0)
            report.assert_called_once_with([dict(id='fixture', status='deferred', reason='io_pressure', io_full_avg60=10.01)])
            perform.assert_not_called()
            self.assertEqual(runner.state(), initial)
            self.assertEqual(config.load(self.registry), self.data)
            self.assertEqual(cli.main(['dispatch']), 0)
            perform.assert_called_once()
            self.assertEqual(runner.state()['last_apply']['fixture'], result['at'])
            self.assertFalse(config.load(self.registry)['policies'][0]['enabled'])
            self.assertEqual(cli.main(['dispatch']), 0)
            self.assertEqual(sample.call_count, 2)

    def test_timer_rechecks_pressure_without_hiding_earlier_failure(self):
        self.p.update(enabled=True)
        self.data['policies'].append(dict(self.p, id='later', root=str(self.home / 'other')))
        config.save(self.data, self.registry)
        failed = dict(id='fixture', mode='apply', status='blocked', at=time.time())
        with (patch.dict('os.environ', TRIGGER_UNIT='mach-clean-cleanup.timer'), patch.object(deploy, 'due', return_value=True),
              patch.object(cli, '_io_full_avg60', side_effect=[None, 21.0]), patch.object(cli, 'report') as report,
              patch.object(cli, 'perform', return_value=failed) as perform):
            self.assertEqual(cli.main(['dispatch']), 1)
            perform.assert_called_once_with(self.p, True)
            self.assertEqual(runner.state()['history'], [failed])
            report.assert_called_once_with([failed, dict(id='later', status='deferred', reason='io_pressure', io_full_avg60=21.0)])

    def test_dispatch_consumes_same_registry(self):
        self.p['enabled'] = True
        config.save(self.data, self.registry)

        def service(*args, **kwargs):
            self.assertEqual(cli.main(['dispatch']), 0)
            return {'returncode': 0, 'output': ''}

        applied = dict(id='fixture', status='success', mode='apply', at=time.time())
        with (patch.dict('os.environ', TRIGGER_UNIT='mach-clean-cleanup.timer'),
              patch.object(cli, '_io_full_avg60', side_effect=AssertionError),
              patch.object(management, 'command', side_effect=service), patch.object(cli, 'report') as report,
              patch.object(management, 'perform', return_value=applied) as perform, patch.object(deploy, 'due') as due):
            result = management.enqueue(['fixture'], apply=True)
            perform.assert_called_once_with(self.p, True)
            due.assert_not_called()
            report.assert_called_once_with(result)
        self.assertEqual(result['status'],'success')
        self.assertFalse((self.state/'request.json').exists())
        self.assertEqual(runner.state()['latest']['fixture']['status'],'success')

    def test_offline_advisor_sandbox_contract(self):
        from tc import enroll
        advisor=self.home/'advisor'
        advisor.write_text('''#!/usr/bin/python3 -I
import json,os,sys
request=json.load(sys.stdin)
assert not os.path.exists('/home')
try:
 open('/usr/mach-clean-write-denied','w')
except OSError:
 pass
else:
 raise RuntimeError('system mount should be readonly')
print(json.dumps(dict(id='advisor-fixture',name='fixture',kind='directory',root='__ROOT__',enabled=False,retention_days=14)))
''')
        advisor.chmod(0o700)
        result=enroll.advisor({'facts':{'content_read':False},'proposal':self.p},[str(advisor)])
        self.assertFalse(result['enabled'])
        self.assertEqual(result['root'],self.p['root'])

    def test_restore_recreates_timer_removed_with_wants_link(self):
        original='[Timer]\nOnCalendar=*-*-* 00,06,12,18:17:00\n'
        config.atomic_json(self.state/'deployment-rollback.json',{'previous':{},
            'legacy_timers':{'crypto-quant-coop-gc.timer':'enabled'},
            'legacy_timer_contents':{'crypto-quant-coop-gc.timer':original}})
        with patch.object(deploy,'command',return_value={'returncode':0,'output':''}):
            result=deploy.restore()
        self.assertEqual(result['status'],'success')
        self.assertEqual((self.units/'crypto-quant-coop-gc.timer').read_text(),original)

    def test_activity_snapshot_freshness_and_failure_closed(self):
        from tc import activity
        context={'refs':{'/tmp/test'},'sessions':{'session'},'commands':[('python','secret-token'),('java','/opt/pycharm/jbr/bin/java')]}
        with patch.object(activity,'scan_live_references',return_value=context):
            activity.produce()
        value=config.parse((self.state/'activity.json').read_text())
        self.assertNotIn('secret-token',str(value))
        with patch.object(runner,'command',return_value={'returncode':0}):
            self.assertEqual(activity.consume()['refs'],{'/tmp/test'})
            value['at']=time.time()-10
            config.atomic_json(self.state/'activity.json',value)
            with self.assertRaises(RuntimeError):
                activity.consume()
        with patch.object(runner,'command',return_value={'returncode':1,'output':'denied'}):
            with self.assertRaises(RuntimeError):
                activity.consume()

    def test_preview_does_not_postpone_apply(self):
        now=time.time()
        s={'latest':{'fixture':{'at':now,'mode':'preview'}},'enabled_since':{'fixture':now-90000},'last_apply':{'fixture':now-90000}}
        self.assertTrue(deploy.due(self.p,s,now))

    def test_next_attempt_matches_due_and_six_hour_slot(self):
        now=datetime(2026,12,6,12,18).timestamp()
        p=dict(self.p,enabled=True,calendar='six-hourly-17')
        s={'latest':{},'enabled_since':{'fixture':now-90000},'last_apply':{'fixture':now}}
        expected=datetime(2026,12,6,18,17).timestamp()
        self.assertFalse(deploy.due(p,s,now))
        self.assertEqual(deploy.next_attempt(p,s,now),expected)
        s['last_apply']['fixture']=now-90000
        self.assertTrue(deploy.due(p,s,now))
        self.assertEqual(deploy.next_attempt(p,s,now),now)
        self.assertIsNone(deploy.next_attempt(dict(p,enabled=False),s,now))

    def test_admin_commands_preserve_terminal_session(self):
        from tc import system
        import subprocess
        argv=['/usr/bin/sudo','-n','/usr/bin/true']
        with patch.object(system.subprocess,'run',return_value=subprocess.CompletedProcess(argv,0,'verified')) as run:
            result=system.admin_command(argv)
        self.assertEqual(result['returncode'],0)
        self.assertEqual(run.call_args.args[0],argv)
        self.assertIs(run.call_args.kwargs['start_new_session'],False)

    def test_missing_admin_auth_does_not_install_anything(self):
        from tc import system
        with patch.object(system,'admin_command',return_value={'returncode':1,'output':'interactive authentication required'}) as run:
            result=system.install()
        self.assertEqual(result['status'],'needs_admin')
        self.assertFalse(result['executed'])
        self.assertIn('真实交互终端',result['next'])
        self.assertEqual(run.call_count,1)

    def test_system_marker_distinguishes_missing_unreadable_and_untrusted(self):
        import stat
        from types import SimpleNamespace
        with patch.object(runner, 'Path') as path:
            marker = path.return_value
            marker.lstat.side_effect = FileNotFoundError('missing')
            self.assertIs(runner.system_install_state(), False)
            marker.lstat.side_effect = PermissionError('denied')
            self.assertIsNone(runner.system_install_state())
            marker.lstat.side_effect = None
            for mode, uid, expected in ((stat.S_IFREG | 0o644, 0, True),
                                        (stat.S_IFLNK | 0o777, 0, None),
                                        (stat.S_IFREG | 0o666, 0, None),
                                        (stat.S_IFREG | 0o644, 1000, None)):
                with self.subTest(mode=mode, uid=uid):
                    marker.lstat.return_value = SimpleNamespace(st_mode=mode, st_uid=uid)
                    self.assertIs(runner.system_install_state(), expected)

    def test_system_policy_unknown_is_not_not_installed_or_cli_success(self):
        from tc import cli
        import contextlib
        import io
        p=dict(id='system', name='system', kind='system', action='journal', enabled=False)
        config.save({'version':1, 'policies':[p]}, self.registry)
        for value, status in ((True, 'managed_native'), (False, 'needs_admin'), (None, 'unverified')):
            with self.subTest(value=value), patch.object(runner, 'system_install_state', return_value=value):
                self.assertEqual(runner.perform(p)['status'], status)
                with contextlib.redirect_stdout(io.StringIO()):
                    self.assertEqual(cli.main(['preview', 'system']), 0 if value is True else 1)

    def test_system_install_does_not_repeat_reclaim_when_marker_exists_or_unreadable(self):
        from tc import system
        for value in (True, None):
            with self.subTest(value=value), patch.object(system,'auth_status',return_value=None), patch.object(system,'system_install_state',return_value=value), patch.object(system,'copy_program') as copy_program, patch.object(system,'admin_command') as run:
                result=system.install()
                self.assertEqual(result['status'],'unverified')
                self.assertFalse(result['executed'])
                self.assertIn('system-finish',result['next'])
                copy_program.assert_not_called()
                run.assert_not_called()
        with patch.object(system,'auth_status',return_value=None), patch.object(system,'system_install_state',return_value=False), patch.object(system,'copy_program'), patch.object(system,'admin_command',return_value={'returncode':0,'output':'{}'}) as run:
            self.assertEqual(system.install()['status'],'success')
            self.assertEqual([c.args[0][-1] for c in run.call_args_list],['--install','--reclaim'])

    def test_root_config_mode_does_not_inherit_private_umask(self):
        import os
        spec=importlib.util.spec_from_file_location('root_modes',(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean')/'scripts/system-maintenance.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        target=self.home/'root-config/limits.conf'
        old=os.umask(0o077)
        try:
            with patch.object(module,'checked',side_effect=Path):
                module.write(target,'fixture')
        finally:
            os.umask(old)
        self.assertEqual(target.stat().st_mode & 0o777,0o644)

    def test_status_directory_public_only_for_known_metadata(self):
        import os
        spec=importlib.util.spec_from_file_location('status_modes',(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean')/'scripts/system-maintenance.py')
        module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
        directory=self.home/'status';directory.mkdir(mode=0o700)
        real_path=Path
        def path(value):
            return directory if str(value)=='/etc/t-c' else real_path(value)
        with patch.object(module,'Path',side_effect=path):
            module.status_directory()
            self.assertEqual(directory.stat().st_mode & 0o777,0o755)
            (directory/'unknown-secret').write_text('fixture')
            os.chmod(directory,0o700)
            with self.assertRaisesRegex(RuntimeError,'未识别文件'):
                module.status_directory()
            self.assertEqual(directory.stat().st_mode & 0o777,0o700)

    def test_system_finish_never_repeats_reclaim(self):
        from tc import system
        with patch.object(system,'auth_status',return_value=None), patch.object(system,'copy_program'), patch.object(system,'admin_command',return_value={'returncode':0,'output':'{}'}) as run:
            result=system.finish()
        self.assertEqual(result['status'],'success')
        self.assertFalse(result['reclaim_repeated'])
        self.assertEqual([call.args[0][-1] for call in run.call_args_list],['--repair-status','--inventory','--status'])

    def test_root_restore_can_recover_before_timer_written(self):
        spec=importlib.util.spec_from_file_location('root_restore_fixture',(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean')/'scripts/system-maintenance.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        module.BASE=self.home/'root-state'
        module.BASE.mkdir()
        (module.BASE/'system-originals.json').write_text('{"/etc/fixture.conf":"original"}')
        real_path=Path
        def path(value):
            if str(value)=='/etc/systemd/system/t-c-system.timer':
                from unittest.mock import Mock
                return Mock(exists=lambda:False)
            return real_path(value)
        with patch.object(module,'Path',side_effect=path), patch.object(module,'write') as write, patch.object(module,'checked'), patch.object(module,'call') as call:
            self.assertEqual(module.restore()['status'],'success')
            write.assert_called_once_with('/etc/fixture.conf','original')
            self.assertFalse(any('disable' in x.args[0] for x in call.call_args_list))

    def test_root_logrotate_transform_retains_log_paths(self):
        spec=importlib.util.spec_from_file_location('system_maintenance',(Path(__file__).resolve().parents[2] / 'src/machinepilot/plugins/smart_clean')/'scripts/system-maintenance.py')
        module=importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        original='/var/log/syslog\n/var/log/auth.log\n{\n rotate 4\n weekly\n delaycompress\n postrotate\n /usr/lib/rsyslog/rsyslog-rotate\n endscript\n}\n'
        text=module.rotate_config(original)
        self.assertIn('/var/log/auth.log',text)
        self.assertIn('maxsize 100M',text)
        self.assertNotIn('weekly',text)
        self.assertIn('rotate 7',text)


if __name__=='__main__':
    unittest.main()
