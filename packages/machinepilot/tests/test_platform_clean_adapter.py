import os
from pathlib import Path
import time

import pytest
from machinepilot.core.execution import Executor
from machinepilot.core.registry import Registry
from machinepilot.layout import Layout
from test_platform_execution import resource,wait


def old(path):
    path.parent.mkdir(parents=True,exist_ok=True);path.write_text('fixture')
    at=time.time()-3*86400;os.utime(path,(at,at))


@pytest.mark.parametrize('mode',['trash','archive'])
def test_real_clean_adapter_and_recovery(tmp_path,mode):
    root=tmp_path/'temporary-files';root.mkdir();old(root/'old.log')
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-clean',root,{'mode':mode,'retention_days':1},{'trash':True,'archive':True,'write':True,'restore':True})
    executor=Executor(layout)
    try:
        result=wait(layout,executor.submit('fixture')['run_id'])
        assert result['status']=='success',result
        assert result['result']['undo_available'] and not (root/'old.log').exists()
        undo=wait(layout,executor.submit('fixture',source_run=result['id'])['run_id'])
        assert undo['status']=='success',undo
        assert (root/'old.log').read_text()=='fixture'
    finally:executor.close()


def test_unknown_structure_is_local_withhold_not_global_gate(tmp_path):
    root=tmp_path/'temporary-files';root.mkdir();old(root/'known/a.log')
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-clean',root,{'retention_days':1},{'trash':True,'restore':True})
    executor=Executor(layout)
    try:
        assert wait(layout,executor.submit('fixture')['run_id'])['status']=='success'
        old(root/'known/b.log');old(root/'new/c.log')
        plan=executor.plan('fixture')
        assert plan.status=='ready' and plan.snapshot['unknown_directories']==['new']
        assert [item['relative_path'] for item in plan.actions]==['known/b.log']
        assert wait(layout,executor.submit('fixture',plan=plan.model_dump())['run_id'])['status']=='success'
        assert (root/'new/c.log').exists()
        second=executor.plan('fixture')
        assert second.snapshot['unknown_directories']==['new'] and second.status=='unchanged'
        acknowledged=executor.call(Registry(layout).get('fixture'),'accept-structure',directories=second.snapshot['structure'])
        assert acknowledged['executed'] is False
        ready=executor.plan('fixture')
        assert [item['relative_path'] for item in ready.actions]==['new/c.log']
        assert wait(layout,executor.submit('fixture',plan=ready.model_dump())['run_id'])['status']=='success'
    finally:executor.close()
