import json
import threading
import time

import pytest
from pydantic import ValidationError

from machinepilot.config import ConfigError
from machinepilot.core.catalog import Catalog
from machinepilot.core.models import Permissions
from machinepilot.core.registry import Registry, read_yaml
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.process import ProcessCancelled, run_process
from machinepilot.store import BusyError


def test_zero_plugins_and_strict_permissions(tmp_path):
    catalog=Catalog(Layout.resolve(tmp_path/'control'))
    plugins=catalog.list()
    assert len(plugins)==8 and all(not item['enabled'] for item in plugins)
    with pytest.raises(ValidationError):Permissions(write='true')
    with pytest.raises(ValidationError):Permissions(read_paths=['/'])
    assert catalog.activate('smart-health')['enabled']
    assert catalog.directory('smart-health').name=='smart_health'
    catalog.uninstall('smart-health')
    with pytest.raises(ConfigError,match='未启用'):catalog.directory('smart-health')


def test_yaml_single_source_and_revision(tmp_path):
    layout=Layout.resolve(tmp_path/'control');registry=Registry(layout)
    resource={'id':'downloads','name':'整理','plugin':'smart-organizer','path':str(tmp_path)}
    saved=registry.save(resource,create=True)
    assert registry.get('downloads')==saved
    saved.name='修改后的名称'
    assert registry.save(saved.model_dump(),expected_revision=1).revision==2
    with pytest.raises(ConfigError,match='变化'):registry.save(saved.model_dump(),expected_revision=1)
    path=tmp_path/'duplicate.yaml';path.write_text('enabled: false\nenabled: true\n')
    with pytest.raises(ConfigError,match='重复'):read_yaml(path)


def test_overlap_write_locks_and_read_concurrency(tmp_path):
    root=tmp_path/'files';root.mkdir()
    with State(tmp_path/'state') as first,State(tmp_path/'state') as second:
        with (
            first.lease('reader',[root],write=False),
            second.lease('reader2',[root/'nested'],write=False),
            pytest.raises(BusyError),
            second.lease('writer',[root/'nested'],write=True),
        ):
            pass
        with first.lease('writer',[root],write=True):
            with second.lease('unrelated',[tmp_path/'other'],write=True):pass
            with pytest.raises(BusyError), second.lease('reader',[root/'nested']):pass


def test_mixed_read_write_leases_and_atomic_dedup(tmp_path):
    root=tmp_path/'source';target=tmp_path/'target'
    with State(tmp_path/'state') as first,State(tmp_path/'state') as second:
        with first.lease('backup',{root:False,target:True}):
            with second.lease('reader',{root:False}):pass
            with pytest.raises(BusyError), second.lease('writer',{root/'file':True}):pass
            with pytest.raises(BusyError), second.lease('destination-reader',{target:False}):pass
        run=first.queue('fixture','operate',{},unique=True)
        with pytest.raises(BusyError):second.queue('fixture','operate',{},unique=True)
        assert first.cancel(run)
        assert second.queue('fixture','operate',{},unique=True)!=run


def test_queue_cancel_and_crash_is_unknown(tmp_path):
    with State(tmp_path/'state') as state:
        first=state.queue('health','operate',{'value':1})
        assert state.claim(first)=={'value':1}
        assert state.claim(first) is None
        state.db.execute('UPDATE run_requests SET owner_pid=-1 WHERE run_id=?',(first,));state.db.commit()
        assert state.recover()==[first]
        assert state.history()[0]['status']=='unknown'
        pending=state.queue('health','operate',{})
        assert state.cancel(pending) and state.claim(pending) is None


def test_process_cancel_kills_group():
    event=threading.Event()
    timer=threading.Timer(0.2,event.set);timer.start()
    started=time.monotonic()
    try:
        with pytest.raises(ProcessCancelled):
            run_process(['/usr/bin/python3','-I','-c','import time;time.sleep(30)'],cancel_event=event)
    finally:timer.cancel()
    assert time.monotonic()-started<3


def extension(directory,version='1.0.0',permissions=()):
    directory.mkdir()
    (directory/'plugin.toml').write_text('[plugin]\nid="smart-fixture"\nname="fixture"\nversion="'+version+'"\npermissions='+json.dumps(list(permissions))+'\n')
    (directory/'plugin.py').write_text('raise RuntimeError("listing/installing must not execute me")')
    (directory/'policy.schema.json').write_text('{"type":"object","additionalProperties":false}')
    return directory


def test_extension_install_upgrade_rollback_and_uninstall(tmp_path):
    catalog=Catalog(Layout.resolve(tmp_path/'control'))
    one=extension(tmp_path/'one');two=extension(tmp_path/'two','2.0.0')
    assert catalog.install(one)['version']=='1.0.0'
    assert not catalog.list()[-1]['enabled']
    catalog.activate('smart-fixture')
    assert catalog.directory('smart-fixture').name=='1.0.0'
    catalog.install(two)
    catalog.rollback('smart-fixture');catalog.activate('smart-fixture')
    assert catalog.directory('smart-fixture').name=='1.0.0'
    catalog.uninstall('smart-fixture')
    removed=next(p for p in catalog.list() if p['id']=='smart-fixture')
    assert removed['removed'] and not removed['installed'] and not removed['enabled']
    with pytest.raises(ConfigError):catalog.directory('smart-fixture')
    assert (catalog.root/'smart-fixture/1.0.0/plugin.py').exists()
    assert catalog.restore('smart-fixture')['enabled'] is False
    with pytest.raises(ConfigError):catalog.directory('smart-fixture')
    catalog.activate('smart-fixture')
    assert catalog.directory('smart-fixture').name=='1.0.0'


def test_extension_requires_grant_and_rejects_symlinks(tmp_path):
    catalog=Catalog(Layout.resolve(tmp_path/'control'));source=extension(tmp_path/'source',permissions=['write'])
    with pytest.raises(ConfigError,match='未明确授权'):catalog.install(source)
    (source/'escape').symlink_to(tmp_path)
    with pytest.raises(ConfigError,match='符号链接'):catalog.install(source,grant=['write'])
