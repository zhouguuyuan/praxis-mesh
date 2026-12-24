import json
from pathlib import Path
import time

from machinepilot.core.catalog import Catalog
from machinepilot.core.execution import Executor
from machinepilot.core.registry import Registry
from machinepilot.core.state import State
from machinepilot.layout import Layout


def wait(layout,run_id):
    deadline=time.monotonic()+15
    while time.monotonic()<deadline:
        with State(layout.paths.state) as state:
            row=state.db.execute('SELECT * FROM runs WHERE id=?',(run_id,)).fetchone()
        if row['status'] not in {'pending','running'}:
            return dict(row,result=json.loads(row['result']) if row['result'] else None)
        time.sleep(0.03)
    raise AssertionError('job did not finish')


def resource(layout,plugin,root,policy,permissions):
    catalog=Catalog(layout);catalog.activate(plugin)
    registry=Registry(layout)
    value=registry.save({'id':'fixture','plugin':plugin,'name':'fixture','path':str(root),'policy':policy,'permissions':permissions},create=True)
    value.enabled=True
    return registry.save(value.model_dump(),expected_revision=1)


def test_worker_real_organize_and_no_host_secret_visibility(tmp_path):
    root=tmp_path/'files';root.mkdir();(root/'a.pdf').write_text('paper')
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-organizer',root,{'rules':[{'pattern':'*.pdf','destination':'papers'}]},{'write':True})
    executor=Executor(layout)
    try:
        proposal=executor.plan('fixture')
        assert proposal.status=='ready'
        assert (root/'a.pdf').exists()  # plan 不移动
        run=executor.submit('fixture',plan=proposal.model_dump())
        result=wait(layout,run['run_id'])
        assert result['status']=='success',result
        assert (root/'papers/a.pdf').read_text()=='paper'
    finally:executor.close()


def test_undo_after_disable_does_not_depend_on_new_normal_plan(tmp_path):
    root=tmp_path/'files';root.mkdir();(root/'a.pdf').write_text('paper')
    layout=Layout.resolve(tmp_path/'control')
    saved=resource(layout,'smart-organizer',root,{'rules':[{'pattern':'*.pdf','destination':'papers'}]},{'write':True,'restore':True})
    executor=Executor(layout)
    try:
        result=wait(layout,executor.submit('fixture')['run_id'])
        assert result['status']=='success'
        saved.enabled=False
        Registry(layout).save(saved.model_dump(),expected_revision=saved.revision)
        undo=wait(layout,executor.submit('fixture',source_run=result['id'])['run_id'])
        assert undo['status']=='success',undo
        assert (root/'a.pdf').read_text()=='paper'
        assert not (root/'papers/a.pdf').exists()
    finally:executor.close()


def test_worker_health_metrics_and_pending_cancel(tmp_path):
    layout=Layout.resolve(tmp_path/'control')
    import os,psutil
    resource(layout,'smart-health',tmp_path,{'process_names':[psutil.Process().name()]}, {})
    executor=Executor(layout)
    try:
        result=wait(layout,executor.submit('fixture')['run_id'])
        assert result['status']=='success',result
        assert result['result']['data']['sample']['memory_available_bytes']>0
        assert result['result']['data']['sample']['producer']=='host-psutil'
        assert os.getpid() in [process['pid'] for process in result['result']['data']['sample']['processes']]
        assert result['result']['data']['actions_taken']==[]
    finally:executor.close()


def test_third_party_worker_is_readonly_without_grant(tmp_path):
    source=tmp_path/'plugin';source.mkdir()
    (source/'plugin.toml').write_text('[plugin]\nid="smart-isolation"\nname="isolation"\nversion="1.0.0"\n')
    (source/'policy.schema.json').write_text('{"type":"object"}')
    (source/'plugin.py').write_text('''import json,sys
from pathlib import Path
request=json.load(sys.stdin)
try:
 Path(request['resource']['path'],'original.txt').write_text('unauthorized')
except OSError:
 denied=True
else:
 denied=False
print(json.dumps({'ok':True,'result':{'denied':denied,'private_home_visible':Path(request['resource']['policy']['outside']).exists()}}))
''')
    root=tmp_path/'files';root.mkdir();(root/'original.txt').write_text('original')
    layout=Layout.resolve(tmp_path/'control');catalog=Catalog(layout)
    catalog.install(source);catalog.activate('smart-isolation')
    secret=tmp_path/'private-secret';secret.write_text('not mounted')
    saved=Registry(layout).save({'id':'fixture','plugin':'smart-isolation','name':'fixture','path':str(root),'policy':{'outside':str(secret)}},create=True)
    executor=Executor(layout)
    try:
        result=executor.call(saved,'discover')
        assert result['denied'] and not result['private_home_visible']
        assert (root/'original.txt').read_text()=='original'
    finally:executor.close()
