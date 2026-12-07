import copy
from pathlib import Path
import sys

import pytest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'src/machinepilot/plugins/smart_clean/src'))
from tc import config,deploy,management,runner


@pytest.fixture
def domain(tmp_path,monkeypatch):
    project=tmp_path/'project';project.mkdir();(project/'runtime').mkdir()
    entry=project/'tools/scripts/project_cleanup.py';entry.parent.mkdir(parents=True);entry.write_text('# fixture; not executed\n')
    state=tmp_path/'state';units=tmp_path/'.config/systemd/user';units.mkdir(parents=True)
    registry=tmp_path/'registry.json'
    policy={'id':'crypto-maintenance','name':'fixture','kind':'legacy_gc','action':'crypto-maintenance','root':str(project),'enabled':False,'retention_days':7}
    for module,name,value in ((config,'HOME',tmp_path),(config,'CONFIG',registry),(config,'STATE',state),(deploy,'UNIT_DIR',units)):
        monkeypatch.setattr(module,name,value)
    config.save({'version':1,'policies':[policy]},registry)
    formal='[Unit]\nDescription=fixture maintenance\n[Service]\nType=oneshot\nExecStart=/usr/bin/python3 -I /tmp/formal.py --target maintenance --apply --tmp-days 7 --maintenance-domains tmp docs coop_diagnostics start runs --json\nProtectSystem=strict\nReadWritePaths='+str(project/'runtime')+'\n'
    fixture={'text':formal,'active':'inactive','preview_rc':0,'calls':[]}
    def command(argv,**kwargs):
        fixture['calls'].append(list(argv))
        output='';rc=0
        if 'cat' in argv:output=fixture['text'] if argv[-1].endswith('.service') else '[Timer]\nOnCalendar=daily\n'
        if 'is-active' in argv:output=fixture['active'];rc=3 if output=='inactive' else 0
        if 'is-enabled' in argv:output='disabled';rc=1
        if 'start' in argv and argv[-1]=='mach-clean-crypto-maintenance-preview.service':rc=fixture['preview_rc']
        return {'returncode':rc,'output':output,'output_truncated':False}
    monkeypatch.setattr(deploy,'command',command)
    monkeypatch.setattr(runner,'command',command)
    monkeypatch.setattr(management,'command',command)
    # 真实 systemd-analyze 由独立测试验证；其余 fixture 不连接宿主服务管理器。
    monkeypatch.setattr(deploy,'verify',lambda contents:None)
    return fixture,policy,registry,state,units


def test_disabled_domain_has_legal_prepare_enable_install_path(domain):
    fixture,policy,registry,state,units=domain
    with pytest.raises(Exception,match='启用前预览'):management.change(policy['id'],enabled=True)
    before=registry.read_bytes()
    prepared=deploy.prepare(policy['id'])
    assert prepared['enabled'] is False and prepared['ownership_transferred'] is False and prepared['helpers_executed'] is False
    assert registry.read_bytes()==before and not (state/'migration.json').exists()
    assert not any(action in command for command in fixture['calls'] for action in ('start','stop','enable','disable'))
    preview=(units/'mach-clean-crypto-maintenance-preview.service').read_text()
    assert '--apply' not in preview and '--maintenance-domains' in preview and 'ProtectSystem=strict' in preview
    assert management.change(policy['id'],enabled=True)['enabled'] is True
    assert any('start' in command and 'mach-clean-crypto-maintenance-preview.service' in command for command in fixture['calls'])
    assert deploy.install()['status']=='success'
    assert (state/'migration.json').exists()


@pytest.mark.parametrize('failure',['active','one-shot','sandbox','wide-write','empty-write','extra-hook'])
def test_prepare_rejects_unsafe_or_inflight_source_without_side_effect(domain,failure):
    fixture,policy,registry,state,units=domain
    before=registry.read_bytes()
    if failure=='active':fixture['active']='active'
    if failure=='one-shot':fixture['text']+='\n# --maintenance-paths-file=/tmp/one-time-list\n'
    if failure=='sandbox':fixture['text']=fixture['text'].replace('ProtectSystem=strict','ProtectSystem=false')
    if failure=='wide-write':fixture['text']=fixture['text'].split('ReadWritePaths=')[0]+'ReadWritePaths='+policy['root']+'\n'
    if failure=='empty-write':fixture['text']=fixture['text'].split('ReadWritePaths=')[0]+'ReadWritePaths=   \n'
    if failure=='extra-hook':fixture['text']+='ExecStartPost=/bin/false\n'
    with pytest.raises(RuntimeError):deploy.prepare(policy['id'])
    assert not list(units.iterdir()) and registry.read_bytes()==before
    assert not any(action in command for command in fixture['calls'] for action in ('start','stop','enable','disable'))


def test_prepared_domain_still_requires_real_preview_success(domain):
    fixture,policy,registry,state,units=domain
    deploy.prepare(policy['id']);fixture['preview_rc']=1
    with pytest.raises(Exception,match='启用前预览'):management.change(policy['id'],enabled=True)
    assert config.load(registry)['policies'][0]['enabled'] is False
    assert not (state/'migration.json').exists()


def test_cli_request_uses_same_restricted_queue(domain,monkeypatch,capsys):
    from tc import cli
    calls=[]
    monkeypatch.setattr(management,'enqueue',lambda ids,apply=False:(calls.append((ids,apply)) or {'status':'success'}))
    assert cli.main(['request','crypto-maintenance'])==0
    assert cli.main(['request','crypto-maintenance','--apply'])==0
    assert calls==[(['crypto-maintenance'],False),(['crypto-maintenance'],True)]


def test_prepare_unit_uses_real_systemd_verify(domain,monkeypatch):
    fixture,policy,registry,state,units=domain
    from machinepilot.process import run_process
    generated=deploy.legacy_helpers(policy)
    for name,text in generated.items():(units/name).write_text(text)
    result=run_process(['/usr/bin/systemd-analyze','--user','verify',*[str(units/name) for name in generated]])
    assert result['returncode']==0,result
