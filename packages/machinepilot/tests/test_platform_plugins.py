import os
from pathlib import Path
import sqlite3

import pytest

from machinepilot.config import ConfigError
from machinepilot.core.context import Context
from machinepilot.core.models import Resource
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.plugins.smart_health import engine as health
from machinepilot.plugins.smart_organizer import engine as organizer
from machinepilot.plugins.smart_backup import engine as backup
from machinepilot.plugins.smart_workspace import engine as workspace


def context(tmp_path,plugin,policy=None,permissions=None):
    root=tmp_path/'files';root.mkdir(exist_ok=True)
    resource=Resource(id='fixture',name='fixture',plugin=plugin,path=str(root),policy=policy or {},permissions=permissions or {})
    layout=Layout.resolve(tmp_path/'control')
    state=State(layout.paths.state/'resources/fixture')
    return resource,Context(layout,resource,state,'fixture-run')


def test_health_sustained_anomaly_and_no_recovery():
    sample={key:0 for key in ('cpu_percent','memory_percent','swap_percent','disk_percent','load_per_cpu')}
    sample['memory_percent']=99
    previous=None
    for index in range(3):
        previous=health.evaluate(sample,{'consecutive_samples':3},previous)
        assert bool(previous['anomalies'])==(index==2)
        assert previous['actions_taken']==[]
    sample['memory_percent']=20
    assert health.evaluate(sample,{},previous)['anomalies']==[]


def test_organizer_real_move_conflict_and_undo(tmp_path):
    resource,ctx=context(tmp_path,'smart-organizer',{'rules':[{'pattern':'*.pdf','destination':'papers'}]}, {'write':True})
    root=Path(resource.path)
    (root/'first.pdf').write_text('paper');(root/'second.pdf').write_text('second')
    (root/'papers').mkdir();(root/'papers/second.pdf').write_text('existing')
    proposal=organizer.plan(resource,ctx)
    assert len(proposal.actions)==2
    result=organizer.execute(resource,proposal,ctx)
    assert result.status=='partial' and result.undo_available
    assert (root/'papers/first.pdf').read_text()=='paper'
    assert (root/'second.pdf').read_text()=='second'
    assert (root/'papers/second.pdf').read_text()=='existing'
    undo=organizer.undo(resource,'fixture-run',ctx)
    assert undo.status=='partial'  # 未移动的冲突记录不会覆盖已有文件
    assert (root/'first.pdf').read_text()=='paper'
    assert (root/'papers/second.pdf').read_text()=='existing'
    ctx.state.db.close()


def test_organizer_changed_candidate_and_path_escape(tmp_path):
    resource,ctx=context(tmp_path,'smart-organizer',{'rules':[{'pattern':'*.txt','destination':'sorted'}]}, {'write':True})
    path=Path(resource.path)/'draft.txt';path.write_text('initial')
    proposal=organizer.plan(resource,ctx);path.write_text('new content')
    assert organizer.execute(resource,proposal,ctx).status=='partial'
    assert path.read_text()=='new content'
    resource.policy['rules'][0]['destination']='../outside'
    with pytest.raises(ConfigError):organizer.plan(resource,ctx)
    ctx.state.db.close()


def test_backup_real_restic_roundtrip_and_sqlite(tmp_path,monkeypatch):
    repo=tmp_path/'restic';restored=tmp_path/'restored'
    monkeypatch.setenv('MACH_FIXTURE_PASSWORD','fixture-not-a-secret')
    resource,ctx=context(tmp_path,'smart-backup',{'repository':str(repo),'password_env':'MACH_FIXTURE_PASSWORD','database_mode':'sqlite-online','restore_directory':str(restored)},
        {'backup':True,'restore':True,'read_paths':[str(repo)],'write_paths':[str(repo),str(restored)]})
    root=Path(resource.path)
    (root/'note.txt').write_text('recover me')
    with sqlite3.connect(root/'data.sqlite3') as db:
        db.execute('CREATE TABLE fixture(value TEXT)');db.execute('INSERT INTO fixture VALUES(?)',('consistent row',))
    assert backup.execute(resource,backup.plan(resource,ctx,'init'),ctx).status=='success'
    proposal=backup.plan(resource,ctx)
    result=backup.execute(resource,proposal,ctx)
    assert result.status=='success' and result.data['snapshot_id']
    assert backup.execute(resource,backup.plan(resource,ctx,'check'),ctx).status=='success'
    (root/'note.txt').write_text('changed after backup')
    result=backup.execute(resource,backup.plan(resource,ctx,'restore'),ctx)
    assert result.status=='success'
    destination=restored/root.relative_to('/')
    assert (destination/'note.txt').read_text()=='recover me'
    with sqlite3.connect(destination/'data.sqlite3') as db:
        assert db.execute('SELECT value FROM fixture').fetchone()[0]=='consistent row'
    with pytest.raises(ConfigError,match='尚不存在'):backup.execute(resource,backup.plan(resource,ctx,'restore'),ctx)
    ctx.state.db.close()


def test_backup_database_refusal_and_delete_authorization(tmp_path,monkeypatch):
    resource,ctx=context(tmp_path,'smart-backup',{'repository':str(tmp_path/'repo')}, {'backup':True})
    (Path(resource.path)/'live.duckdb').write_bytes(b'fixture')
    assert backup.plan(resource,ctx).status=='blocked'
    with pytest.raises(ConfigError,match='未授权'):backup.execute(resource,backup.plan(resource,ctx,'retain'),ctx)
    ctx.state.db.close()


def test_workspace_association_does_not_delete(tmp_path):
    resource,ctx=context(tmp_path,'smart-workspace',{'max_depth':3,'ports':False})
    root=Path(resource.path)
    project=root/'project';project.mkdir();(project/'pyproject.toml').write_text('[project]\nname="fixture"')
    (project/'.venv').mkdir();(project/'.venv/pyvenv.cfg').write_text('home=/usr/bin')
    orphan=root/'old-environment';orphan.mkdir();(orphan/'pyvenv.cfg').write_text('home=/usr/bin')
    result=workspace.execute(resource,workspace.plan(resource,ctx),ctx)
    assert result.status=='success'
    assert any(item['project']==str(project) for item in result.data['environments'])
    assert result.data['proposals'][0]['execution_authorized'] is False
    assert (orphan/'pyvenv.cfg').exists()
    ctx.state.db.close()
