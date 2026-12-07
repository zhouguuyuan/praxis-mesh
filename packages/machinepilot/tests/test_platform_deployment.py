import json
from pathlib import Path
import sys
import tempfile
import uuid

import pytest

from machinepilot import deployment
from machinepilot.config import Paths,atomic_json,read_json,ConfigError
from machinepilot.core.application import Application
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource


def test_one_web_unit_producer_preserves_clean_units_and_requires_explicit_rollback(tmp_path,monkeypatch):
    from machinepilot.plugins.smart_clean.src.tc import deploy,config
    layout=Layout.resolve(tmp_path/'control');monkeypatch.setenv('MACH_HOME',str(layout.paths.home))
    monkeypatch.setattr(config,'CONFIG',layout.clean_config);monkeypatch.setattr(config,'STATE',layout.clean_state)
    data={'version':1,'policies':[]}
    previous=deploy.units(data)
    settings={'version':1,'enabled':True,'python':sys.executable,'port':18787}
    atomic_json(layout.paths.config/'console.json',settings)
    current=deploy.units(data)
    assert current['mach-clean-web.service']==deployment.console_unit(layout)
    for name,value in previous.items():
        if name!='mach-clean-web.service':assert current[name]==value
    assert 'ProtectSystem=strict' in current['mach-clean-web.service']
    assert 'MACH_DAEMON_UNIT=mach-clean-web.service' in current['mach-clean-web.service']
    with pytest.raises(RuntimeError,match='console rollback'):deploy.restore()
    stage=tmp_path/'mach-clean-web.service';stage.write_text(current['mach-clean-web.service'])
    result=run_process(['/usr/bin/systemd-analyze','--user','verify',str(stage)])
    assert result['returncode']==0,result


def test_failed_web_restart_restores_only_previous_web(tmp_path,monkeypatch):
    # 只模拟管理命令，不修改真实 user unit。
    home=tmp_path/'home';home.mkdir();monkeypatch.setattr(deployment.Path,'home',lambda:home)
    layout=Layout(Paths(tmp_path/'config',tmp_path/'state'),tmp_path/'data')
    target=home/'.config/systemd/user/mach-clean-web.service';target.parent.mkdir(parents=True)
    old='# Managed by MachinePilot Clean\n[Service]\nExecStart=/usr/bin/true\n';target.write_text(old)
    calls=[]
    def systemctl(*args,check=True):
        calls.append(args)
        if args[0]=='restart':raise ConfigError('fixture restart failure')
        return {'returncode':0,'stdout':'active' if args[0]=='is-active' else 'enabled','stderr':''}
    monkeypatch.setattr(deployment,'systemctl',systemctl)
    with pytest.raises(ConfigError,match='restart failure'):deployment.install(layout,python=sys.executable,port=18787)
    assert target.read_text()==old
    assert not (layout.paths.config/'console.json').exists()
    assert read_json(layout.paths.state/'console-deployment.json')['status']=='failed'
    assert all(all('timer' not in value for value in args) for args in calls)


def test_readonly_daemon_launches_authorized_worker_outside_its_mount_namespace(tmp_path):
    active=run_process(['/usr/bin/systemctl','--user','is-active','mach-clean-web.service'])
    if active['returncode']:pytest.skip('没有现役 Web owner，不能假称 transient worker 实测')
    with tempfile.TemporaryDirectory(prefix='.mach-daemon-fixture-',dir=Path.home()) as directory:
        root=Path(directory);files=root/'files';files.mkdir();(files/'a.pdf').write_text('paper')
        layout=Layout.resolve(root/'control');app=Application(layout)
        resource(layout,'smart-organizer',files,{'rules':[{'pattern':'*.pdf','destination':'papers'}]},{'write':True})
        app.close()
        source=Path(__file__).resolve().parents[1]/'src'
        code='''import sys,json,time
sys.path.insert(0,sys.argv[1])
from machinepilot.core.application import Application
from machinepilot.layout import Layout
app=Application(Layout.resolve(sys.argv[2]))
try:
 job=app.submit('fixture')
 deadline=time.monotonic()+20
 while time.monotonic()<deadline:
  result=app.run(job['run_id'])
  if result['status'] not in ('pending','running'):break
  time.sleep(.05)
 print(json.dumps(result))
finally:app.close()
'''
        name='mach-console-fixture-'+uuid.uuid4().hex
        result=run_process(['/usr/bin/systemd-run','--user','--quiet','--pipe','--wait','--collect','--unit='+name,
            '--property=ProtectSystem=strict','--property=PrivateTmp=true','--property=NoNewPrivileges=true',
            '--property=ReadWritePaths='+str(root/'control'),'-EMACH_DAEMON_UNIT=mach-clean-web.service',
            sys.executable,'-I','-c',code,str(source),str(root/'control')],timeout=30)
        assert result['returncode']==0,result
        actual=json.loads(result['stdout']);assert actual['status']=='success',actual
        assert (files/'papers/a.pdf').read_text()=='paper'
