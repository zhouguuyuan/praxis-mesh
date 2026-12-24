import json
from pathlib import Path
import sys
import threading

import pytest

from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.process import run_process
from machinepilot.store import BusyError
from test_platform_execution import resource,wait
from test_platform_runtimes import provider


def runtime(app, script):
    saved=app.registry.get('fixture')
    if saved.runtimes!={'operate':'fixture'}:
        saved.runtimes={'operate':'fixture'}
        app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    app.registry.save_runtimes({'providers':{},'runtimes':{'fixture':{'kind':'external','argv':[sys.executable,'-I','-c',script]}}})


def test_runtime_change_invalidates_preview_and_queued_work(tmp_path):
    root=tmp_path/'files';root.mkdir();(root/'a.txt').write_text('original')
    app=Application(Layout.resolve(tmp_path/'control'))
    resource(app.layout,'smart-organizer',root,{'classify_unknown':True},{'ai':True,'write':True})
    script='import json;print(json.dumps({"output":{"moves":[]}}))'
    runtime(app,script)
    release=threading.Event()
    try:
        plan=app.plan('fixture')
        runtime(app,script+'\n# new configuration')
        with pytest.raises(ConfigError,match='Runtime'):app.submit('fixture',plan=plan)
        # 两个测试屏障占住执行线程，让排队期间变化可稳定复现。
        futures=[app.executor.pool.submit(release.wait,10) for _ in range(2)]
        plan=app.plan('fixture');queued=app.submit('fixture',plan=plan)
        with pytest.raises(BusyError):app.plugin_action('smart-organizer','disable')
        runtime(app,script+'\n# queued configuration changed')
        release.set()
        result=wait(app.layout,queued['run_id'])
        assert result['status']=='blocked' and '版本' in result['result']['error'],result
        assert (root/'a.txt').read_text()=='original'
    finally:release.set();app.close()


def test_real_runtime_extension_install_sdk_call_cache_and_restore(tmp_path,monkeypatch):
    root=tmp_path/'repo';root.mkdir()
    def git(*args):
        result=run_process(['git','-C',str(root),*args]);assert result['returncode']==0,result
    git('init');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (root/'a.py').write_text('value=1\n');git('add','.');git('commit','-m','fixture');(root/'a.py').write_text('value=2\n')
    app=Application(Layout.resolve(tmp_path/'control'))
    extension='smart-openai-json-runtime'
    try:
        with pytest.raises(ConfigError,match='授权'):app.catalog.install('bundled:runtimes/openai-json')
        app.catalog.install('bundled:runtimes/openai-json',grant=['network']);app.plugin_action(extension,'enable')
        resource(app.layout,'smart-git',root,{}, {'ai':True,'network':True,'read_content':True})
        saved=app.registry.get('fixture');saved.runtimes={'operate':'extension'}
        app.registry.save(saved.model_dump(),expected_revision=saved.revision)
        monkeypatch.setenv('MACH_EXT_FIXTURE_KEY','fixture-not-a-real-key')
        with provider(output={'summary':'extension SDK review','findings':[]}) as (spec,calls):
            app.registry.save_runtimes({'providers':{},'runtimes':{'extension':{'kind':'external','extension':extension,'network':True,
                'config':{'base_url':spec['base_url'],'model':'fixture','api_key_env':'MACH_EXT_FIXTURE_KEY'}}}})
            first=wait(app.layout,app.submit('fixture')['run_id'])
            assert first['status']=='success',first
            assert first['result']['data']['agent']['model']=='fixture-served'
            assert len(calls)==1
            second=wait(app.layout,app.submit('fixture')['run_id'])
            assert second['status']=='skipped' and len(calls)==1,second
        app.plugin_action(extension,'uninstall')
        with pytest.raises(ConfigError):app.catalog.directory(extension)
        restored=app.plugin_action(extension,'restore')
        assert restored['enabled'] is False
        app.plugin_action(extension,'enable')
        assert app.catalog.directory(extension).name=='1.0.0'
    finally:app.close()
