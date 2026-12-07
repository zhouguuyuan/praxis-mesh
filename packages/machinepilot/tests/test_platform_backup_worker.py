from pathlib import Path

from machinepilot.core.execution import Executor
from machinepilot.core.registry import Registry
from machinepilot.layout import Layout
from test_platform_execution import resource,wait


def test_restic_worker_readonly_source_snapshots_check_and_selected_restore(tmp_path,monkeypatch):
    root=tmp_path/'source';root.mkdir();(root/'a.txt').write_text('first snapshot')
    destination=tmp_path/'destinations';destination.mkdir()
    layout=Layout.resolve(tmp_path/'control');monkeypatch.setenv('MACH_RESTIC_FIXTURE','fixture-password-only')
    policy={'repository':str(destination/'repo'),'password_env':'MACH_RESTIC_FIXTURE'}
    resource(layout,'smart-backup',root,policy,{'backup':True,'restore':True,'read_paths':[str(destination)],'write_paths':[str(destination)]})
    executor=Executor(layout)
    try:
        initialized=wait(layout,executor.submit('fixture',action='init')['run_id'])
        assert initialized['status']=='success',initialized
        first=wait(layout,executor.submit('fixture')['run_id']);assert first['status']=='success',first
        first_id=first['result']['data']['snapshot_id']
        (root/'a.txt').write_text('second snapshot')
        second=wait(layout,executor.submit('fixture')['run_id']);assert second['status']=='success',second
        checked=wait(layout,executor.submit('fixture',action='check')['run_id']);assert checked['status']=='success',checked
        listed=wait(layout,executor.submit('fixture',action='snapshots')['run_id']);assert listed['status']=='success',listed
        assert len(listed['result']['data']['result'])==2
        saved=Registry(layout).get('fixture');saved.policy.update(snapshot_id=first_id,restore_directory=str(destination/'restore-first'))
        Registry(layout).save(saved.model_dump(),expected_revision=saved.revision)
        restored=wait(layout,executor.submit('fixture',action='restore')['run_id'])
        assert restored['status']=='success',restored
        target=destination/'restore-first'/str(root.relative_to('/'))/'a.txt'
        assert target.read_text()=='first snapshot'
        assert (root/'a.txt').read_text()=='second snapshot'
        saved=Registry(layout).get('fixture');saved.permissions.backup=False;saved.permissions.restore=False;saved.permissions.write_paths=[]
        Registry(layout).save(saved.model_dump(),expected_revision=saved.revision)
        for action in ('snapshots','check'):
            readonly=wait(layout,executor.submit('fixture',action=action)['run_id'])
            assert readonly['status']=='success',readonly
        import pytest
        from machinepilot.config import ConfigError
        with pytest.raises(ConfigError,match='permanent_delete'):executor.submit('fixture',action='retain')
        saved=Registry(layout).get('fixture');saved.permissions.permanent_delete=True;saved.permissions.write_paths=[str(destination)]
        saved.policy.update(keep_daily=1,keep_weekly=1,keep_monthly=1)
        Registry(layout).save(saved.model_dump(),expected_revision=saved.revision)
        retained=wait(layout,executor.submit('fixture',action='retain')['run_id'])
        assert retained['status']=='success',retained
        assert len(wait(layout,executor.submit('fixture',action='snapshots')['run_id'])['result']['data']['result'])==1
    finally:executor.close()


def test_sqlite_restore_from_repository_without_local_snapshot_record(tmp_path,monkeypatch):
    import sqlite3
    from machinepilot.core.state import State
    root=tmp_path/'source';root.mkdir();dest=tmp_path/'dest';dest.mkdir()
    with sqlite3.connect(root/'state.sqlite3') as db:
        db.execute('CREATE TABLE fixture(value TEXT)');db.execute("INSERT INTO fixture VALUES('snapshot row')")
    monkeypatch.setenv('MACH_RESTIC_FIXTURE','fixture-password-only')
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-backup',root,{'repository':str(dest/'repo'),'password_env':'MACH_RESTIC_FIXTURE','database_mode':'sqlite-online'},
             {'backup':True,'restore':True,'read_paths':[str(dest)],'write_paths':[str(dest)]})
    executor=Executor(layout)
    try:
        assert wait(layout,executor.submit('fixture',action='init')['run_id'])['status']=='success'
        backed=wait(layout,executor.submit('fixture')['run_id']);assert backed['status']=='success',backed
        snapshot=backed['result']['data']['snapshot_id']
        with State(layout.paths.state/'resources/fixture') as state:
            state.set('snapshot:'+snapshot,None);state.set('last_snapshot',None)
        saved=Registry(layout).get('fixture');saved.policy.update(snapshot_id=snapshot[:12],restore_directory=str(dest/'recovered'))
        Registry(layout).save(saved.model_dump(),expected_revision=saved.revision)
        restored=wait(layout,executor.submit('fixture',action='restore')['run_id'])
        assert restored['status']=='success',restored
        with sqlite3.connect(dest/'recovered'/str(root.relative_to('/'))/'state.sqlite3') as db:
            assert db.execute('SELECT value FROM fixture').fetchone()[0]=='snapshot row'
    finally:executor.close()
