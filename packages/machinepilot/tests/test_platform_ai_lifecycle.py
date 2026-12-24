import json
import sys

import pytest
from machinepilot.core.application import Application
from machinepilot.core.registry import Registry
from machinepilot.config import ConfigError
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource,wait


def test_bootstrap_and_reconcile_are_proposals_not_authorization(tmp_path):
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-health',tmp_path,{}, {'ai':True})
    saved=app.registry.get('fixture');saved.enabled=False;saved.runtimes={'bootstrap':'fixture','reconcile':'fixture'}
    saved=app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    script='import json,sys;r=json.load(sys.stdin);print(json.dumps({"output":{"policy":r["context"]["_policy"],"explanation":"fixture only"}}))'
    app.registry.save_runtimes({'providers':{},'runtimes':{'fixture':{'kind':'external','argv':[sys.executable,'-I','-c',script]}}})
    before=app.registry.filename('fixture').read_bytes()
    try:
        for phase in ('bootstrap','reconcile'):
            value=app.propose('fixture',phase)
            assert value['agent']['status']=='success',value
            assert value['applied'] is False and value['permissions_changed'] is False and value['enabled_changed'] is False
            assert app.registry.filename('fixture').read_bytes()==before
            reused=app.propose('fixture',phase)
            assert reused['cached'] is True and reused['model_called'] is False,reused
        spec=app.registry.runtimes()
        spec['runtimes']['fixture']['argv'][-1]=script.replace('fixture only','changed Runtime')
        app.registry.save_runtimes(spec)
        changed=app.propose('fixture')
        assert changed['cached'] is False and changed['agent']['output']['explanation']=='changed Runtime',changed
        saved.permissions.ai=False
        app.registry.save(saved.model_dump(),expected_revision=saved.revision)
        with pytest.raises(ConfigError,match='未授权'):app.propose('fixture')
    finally:app.close()


def test_new_yaml_git_maintain_does_not_clone_domain_policy_or_ignore_runtime(tmp_path):
    root=tmp_path/'repo';root.mkdir()
    for args in (['init'],['config','user.name','Fixture'],['config','user.email','fixture@example.invalid']):
        assert run_process(['git','-C',str(root),*args])['returncode']==0
    (root/'app.py').write_text('value=1\n')
    for args in (['add','app.py'],['commit','-m','fixture']):
        assert run_process(['git','-C',str(root),*args])['returncode']==0
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-git',root,{'mode':'maintain','github':'fixture/repo'},{'ai':True,'read_content':True,'git_commit':True,'git_push':True,'network':True})
    try:
        proposal=app.plan('fixture')
        assert proposal['status']=='blocked' and not proposal['actions']
        assert '委托契约' in proposal['warnings'][0]
        with pytest.raises(ConfigError):app.submit('fixture',plan=proposal)
        assert not (layout.paths.state/'resources/fixture/git-engine').exists()
        assert not (layout.git_config/'policy.json').exists()
    finally:app.close()


def test_new_git_review_runtime_swap_and_unchanged_zero_call(tmp_path):
    root=tmp_path/'repo';root.mkdir()
    def git(*args):
        result=run_process(['git','-c','core.hooksPath=/dev/null','-C',str(root),*args])
        assert result['returncode']==0,result
        return result
    git('init');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (root/'app.py').write_text('value = 1\n');git('add','app.py');git('commit','-m','fixture')
    (root/'app.py').write_text('value = 2\n')
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-git',root,{'scan_areas':['app.py']},{'ai':True,'read_content':True})
    saved=app.registry.get('fixture');saved.runtimes={'operate':'fixture'}
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    script='import json;print(json.dumps({"output":{"summary":"fixture review","findings":[]}}))'
    spec={'providers':{},'runtimes':{'fixture':{'kind':'external','argv':[sys.executable,'-I','-c',script]}}}
    app.registry.save_runtimes(spec)
    try:
        first=wait(layout,app.submit('fixture')['run_id'])
        assert first['status']=='success',first
        second=wait(layout,app.submit('fixture')['run_id'])
        assert second['status']=='skipped' and second['result']['data']['model_called'] is False,second
        spec['runtimes']['fixture']['argv'][-1]=script.replace('fixture review','changed runtime')
        app.registry.save_runtimes(spec)
        changed=wait(layout,app.submit('fixture')['run_id'])
        assert changed['status']=='success',changed
        assert changed['result']['data']['agent']['output']['summary']=='changed runtime'
        assert (root/'app.py').read_text()=='value = 2\n'
    finally:app.close()
