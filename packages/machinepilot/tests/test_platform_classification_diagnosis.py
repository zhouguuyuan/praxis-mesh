import json
from pathlib import Path
import sys

import pytest

from machinepilot.core.application import Application
from machinepilot.core.models import AgentResult
from machinepilot.plugins.smart_health import engine as health
from test_platform_execution import resource, wait
from test_platform_plugins import context
from machinepilot.layout import Layout


def configure(app, script):
    saved=app.registry.get('fixture');saved.runtimes={'operate':'fixture'}
    app.registry.save(saved.model_dump(),expected_revision=saved.revision)
    app.registry.save_runtimes({'providers':{},'runtimes':{'fixture':{'kind':'external','argv':[sys.executable,'-I','-c',script]}}})


def test_organizer_ai_metadata_classifies_in_isolation_and_then_zero_call(tmp_path):
    root=tmp_path/'files';root.mkdir();(root/'note.txt').write_text('private content')
    app=Application(Layout.resolve(tmp_path/'control'))
    resource(app.layout,'smart-organizer',root,{'classify_unknown':True},{'write':True,'ai':True})
    script='import json,sys;from pathlib import Path;r=json.load(sys.stdin);print(json.dumps({"output":{"moves":[{"source":"note.txt","destination":"notes/renamed.txt"}]},"usage":{"source_visible":Path('+repr(str(root/'note.txt'))+').exists()}}))'
    configure(app,script)
    try:
        value=wait(app.layout,app.submit('fixture')['run_id'])
        assert value['status']=='success',value
        assert value['result']['data']['classification']['agent']['status']=='success'
        assert not value['result']['data']['classification']['agent']['usage']['source_visible'],value['result']
        assert (root/'notes/renamed.txt').read_text()=='private content'
        next_plan=app.plan('fixture')
        assert not next_plan['snapshot']['classification_requested']
        second=wait(app.layout,app.submit('fixture',plan=next_plan)['run_id'])
        assert second['result']['data']['classification'] is None
    finally:app.close()


@pytest.mark.parametrize('destination',['../escape.txt','.env'])
def test_organizer_rejects_ai_escape_and_caches_failed_attempt(tmp_path,destination):
    root=tmp_path/'files';root.mkdir();(root/'note.txt').write_text('unchanged')
    app=Application(Layout.resolve(tmp_path/'control'))
    resource(app.layout,'smart-organizer',root,{'classify_unknown':True},{'write':True,'ai':True})
    script='import json;print(json.dumps({"output":'+repr({'moves':[{'source':'note.txt','destination':destination}]})+'}))'
    configure(app,script)
    try:
        first=wait(app.layout,app.submit('fixture')['run_id'])
        assert first['status']=='partial',first
        assert not first['result']['data']['moved']
        assert 'Harness' not in first['result']['data']['classification']['error']
        second=wait(app.layout,app.submit('fixture')['run_id'])
        assert second['result']['data']['classification']['cached'] is True
        assert second['result']['data']['classification']['model_called'] is False
        assert second['result']['data']['classification']['error']==first['result']['data']['classification']['error']
        assert app.usage()['agent_results']==1
        assert (root/'note.txt').read_text()=='unchanged'
        assert not (tmp_path/'escape.txt').exists()
    finally:app.close()


def test_health_diagnosis_sustained_dedup_recovery_and_failure(tmp_path):
    saved,ctx=context(tmp_path,'smart-health',{'consecutive_samples':2,'diagnose':True},{'ai':True,'network':True})
    saved.runtimes={'operate':'fixture'}
    ctx.runtime_specs={'providers':{},'runtimes':{'fixture':{'kind':'external','argv':['fixture']}}}
    ctx.runtime_identity=ctx.runtime_specs
    sample={key:0 for key in ('cpu_percent','memory_percent','swap_percent','disk_percent','load_per_cpu')}
    ctx.host_sample=sample
    calls=[]
    def agent(request):
        calls.append(request)
        return AgentResult(status='blocked',error='fixture offline')
    ctx.agent=agent
    try:
        def execute():return health.execute(saved,health.plan(saved,ctx),ctx)
        assert execute().status=='success' and not calls
        sample['memory_percent']=99
        assert execute().data['anomalies']==[] and not calls
        failed=execute()
        assert failed.status=='success' and failed.data['diagnosis']['status']=='blocked'
        assert len(calls)==1
        assert execute().data['diagnosis']['status']=='unchanged' and len(calls)==1
        sample['memory_percent']=0;execute()
        sample['memory_percent']=99;execute();execute()
        assert len(calls)==2
        assert all(not req.allowed_tools and not req.read_paths for req in calls)
        assert failed.data['actions_taken']==[]
    finally:ctx.state.db.close()


def test_health_new_anomaly_between_preview_and_execute_gets_runtime(tmp_path,monkeypatch):
    sample={key:0 for key in ('cpu_percent','memory_percent','swap_percent','disk_percent','load_per_cpu')}
    monkeypatch.setattr(health,'collect',lambda names=():dict(sample))
    app=Application(Layout.resolve(tmp_path/'control'))
    resource(app.layout,'smart-health',tmp_path,{'diagnose':True,'consecutive_samples':1},{'ai':True,'network':True})
    configure(app,'import json;print(json.dumps({"output":{"summary":"fixture diagnosis","recommendations":[]}}))')
    try:
        plan=app.plan('fixture');assert not plan['snapshot']['anomalies']
        sample['memory_percent']=99
        result=wait(app.layout,app.submit('fixture',plan=plan)['run_id'])
        assert result['status']=='success',result
        assert result['result']['data']['diagnosis']['status']=='success',result
    finally:app.close()


def test_gpu_unavailable_is_not_zero_utilization(monkeypatch):
    monkeypatch.setattr(health.shutil,'which',lambda name:None)
    assert health.gpu()['status']=='unavailable'
    assert 'utilization_percent' not in health.gpu()
