from pathlib import Path
import subprocess
import sys

import pytest

from machinepilot.core.application import Application
from machinepilot.config import ConfigError
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource


def test_linked_worktree_environment_and_proposal_reaches_receiving_plugin(tmp_path):
    root=tmp_path/'workspace';root.mkdir();main=root/'main';main.mkdir();linked=root/'linked'
    def git(*args):
        result=run_process(['git','-C',str(main),*args]);assert result['returncode']==0,result
    git('init');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid')
    (main/'source.txt').write_text('original');git('add','.');git('commit','-m','fixture')
    git('worktree','add','--detach',str(linked))
    (linked/'source.txt').write_text('unsaved change')
    (main/'.venv').mkdir();(main/'.venv/pyvenv.cfg').write_text('home = /usr/bin\n')
    orphan=root/'orphan-env';orphan.mkdir();(orphan/'pyvenv.cfg').write_text('home = /usr/bin\n')
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-workspace',root,{'ports':False}, {})
    try:
        facts=app.discover('fixture')
        projects={p['path']:p for p in facts['projects']}
        assert projects[str(linked)]['git']['status']=='dirty'
        assert str(linked) in projects[str(main)]['git']['worktrees']
        assert all(p['task_state']=='unknown' for p in projects.values())
        assert any(e['path']==str(main/'.venv') and e['status']=='associated' for e in facts['environments'])
        assert any(e['path']==str(orphan) and e['status']=='unassociated' for e in facts['environments'])
        index=next(i for i,p in enumerate(facts['proposals']) if p['target_plugin']=='smart-git' and p['path']==str(linked))
        receiver=app.register_proposal('fixture',index,'linked-review','linked review',{'mode':'review'})
        assert receiver['enabled'] is False and receiver['permissions']['ai'] is False and receiver['permissions']['write'] is False
        app.catalog.activate('smart-git')
        with pytest.raises(ConfigError,match='read_paths'):app.discover('linked-review')
        receiver['permissions']['read_paths']=[str(main/'.git')]
        app.save(receiver,revision=receiver['revision'])
        assert app.discover('linked-review')['head']
        assert app.plan('linked-review')['status']=='blocked' # 缺 read_content，不借用工作空间授权。
        with pytest.raises(ConfigError,match='owner'):app.register_proposal('fixture',index,'duplicate','duplicate',{'mode':'review'})
        assert (linked/'source.txt').read_text()=='unsaved change'
    finally:app.close()


def test_workspace_host_listener_crosses_worker_boundary(tmp_path):
    root=tmp_path/'workspace';root.mkdir()
    process=subprocess.Popen([sys.executable,'-I','-c',
        'import socket,time;s=socket.socket();s.bind(("127.0.0.1",0));s.listen();print(s.getsockname()[1],flush=True);time.sleep(30)'],
        cwd=root,stdout=subprocess.PIPE,text=True)
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    try:
        port=int(process.stdout.readline())
        resource(layout,'smart-workspace',root,{'ports':True},{})
        facts=app.discover('fixture')
        assert any(p.get('port')==port and p.get('pid')==process.pid and p.get('project_path')==str(root) for p in facts['ports']),facts
    finally:
        app.close();process.terminate();process.wait(timeout=5);process.stdout.close()


def test_workspace_entry_budget_returns_incomplete_and_no_execution(tmp_path):
    root=tmp_path/'workspace';root.mkdir()
    for name in ('a','b','c'):(root/name).touch()
    layout=Layout.resolve(tmp_path/'control');app=Application(layout)
    resource(layout,'smart-workspace',root,{'ports':False,'max_entries':1},{})
    try:
        facts=app.discover('fixture')
        assert facts['status']=='incomplete' and '预算' in facts['reason']
        assert app.plan('fixture')['status']=='incomplete'
        with pytest.raises(ConfigError,match='阻断'):app.submit('fixture')
    finally:app.close()
