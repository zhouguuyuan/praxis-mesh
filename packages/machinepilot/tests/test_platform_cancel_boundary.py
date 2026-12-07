import json
from pathlib import Path
import sys
import time
import uuid

import psutil
import pytest

from machinepilot.core.application import Application
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource,wait
from test_platform_scheduler import until


def test_other_cli_cancels_worker_and_its_child_without_orphans(tmp_path):
    marker='mach-fixture-cancel-'+uuid.uuid4().hex
    source=tmp_path/'plugin';source.mkdir()
    (source/'plugin.toml').write_text('[plugin]\nid="smart-wait"\nname="fixture wait"\nversion="1.0.0"\n')
    (source/'policy.schema.json').write_text('{"type":"object"}')
    code='import time;time.sleep(30) # '+marker
    (source/'plugin.py').write_text('''import json,sys,subprocess,time
r=json.load(sys.stdin)
if r['operation']=='plan':
 result={'resource_id':r['resource']['id'],'plugin':'smart-wait','configuration':r['resource'],'actions':[{'type':'wait'}]}
elif r['operation']=='execute':
 subprocess.Popen([sys.executable,'-I','-c',CODE])
 time.sleep(30)
 result={'status':'success'}
else:result={}
print(json.dumps({'ok':True,'result':result}))
'''.replace('CODE',repr(code)))
    app=Application(Layout.resolve(tmp_path/'control'));app.catalog.install(source)
    root=tmp_path/'files';root.mkdir()
    resource(app.layout,'smart-wait',root,{}, {})
    children=[]
    try:
        queued=app.submit('fixture')
        def find():
            found=[]
            for p in psutil.Process().children(recursive=True):
                try:
                    if marker in ' '.join(p.cmdline()):found.append(p)
                except psutil.Error:pass
            return found
        children=until(find)
        # 真实另一个 CLI 进程，不共享 Executor.events。
        command=run_process([sys.executable,'-I',str(Path(__file__).resolve().parents[1]/'mach.py'),'--home',str(app.layout.paths.home),'task','cancel',queued['run_id']],timeout=10)
        assert command['returncode']==0,command
        assert json.loads(command['stdout'])['status']=='cancellation_requested'
        result=wait(app.layout,queued['run_id'])
        assert result['status']=='cancelled',result
        def gone():
            return all(not p.is_running() or p.status()==psutil.STATUS_ZOMBIE for p in children)
        until(gone,seconds=3)
    finally:
        app.close()
        for p in children:
            try:
                if p.is_running() and p.status()!=psutil.STATUS_ZOMBIE:p.kill()
            except psutil.Error:pass
