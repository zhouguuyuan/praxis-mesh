"""只读目标目录绑定插件自有实例，不泄露配置，不宣称模型验收。"""
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from urllib.error import HTTPError, URLError

import pytest
from fastapi.testclient import TestClient

from praxismesh import plugin_targets
from praxismesh.plugins.deployment import REQUIRED_PERMISSIONS
from praxismesh.server import create_app, RunInput


@pytest.fixture
def catalog():
    return {'schema':'orchestra.execution-targets.v1','source':'running','executed':False,
            'availability_scope':'local_prerequisites_only',
            'targets':[{'id':'configured-target','model':'model-example','channel':'gateway',
                        'task_supported':True,'available':True,'reason_code':None,
                        'account_ref':'private-account','secret':'never-return',
                        'authentication_verified':True,'generation_verified':True}],
            'default_pool':{'id':'agentos-subordinate','selection':None,'targets':['configured-target'],'available':True}}


class Manager:
    def __init__(self, url='http://127.0.0.1:18999'):
        self.item={'enabled':True,'compatible':True,'granted_permissions':sorted(REQUIRED_PERMISSIONS),
                   'source':{'deployment':{'service_state':{'status':'ready','url':url}}}}
    def get(self, plugin_id):
        assert plugin_id == 'orchestra'
        return deepcopy(self.item)


def test_whitelist_projection_does_not_promote_health_or_leak_fields(catalog):
    catalog['targets'][0]['reason']='private-path-and-token'
    result=plugin_targets.project(catalog)
    assert 'private' not in json.dumps(result)
    target=result['targets'][0]
    assert target['available'] is True
    assert target['authentication_verified'] is False and target['generation_verified'] is False
    assert target['served_model'] is None and target['selected_account'] is None
    assert 'secret' not in target and 'account_ref' not in target


@pytest.mark.parametrize('field,value', [('source','candidate'),('executed',True),('targets',{}),('schema','other')])
def test_bad_contract_is_not_treated_as_available(catalog, field, value):
    catalog[field]=value
    with pytest.raises(plugin_targets.TargetCatalogError):
        plugin_targets.project(catalog)


def test_installed_orchestra_plan_only(tmp_path, monkeypatch):
    """可选互操作测试：使用真实目录生产者和派工解析器，绝不启动原生客户端。"""
    import os
    import subprocess
    from pathlib import Path

    from praxismesh.orchestration import TaskFeatures
    from praxismesh.plugins import PluginManager, deployment
    from praxismesh.sdk import Platform

    python = os.environ.get('ORCHESTRA_TEST_PYTHON')
    if not python:
        pytest.skip('指定已安装 Orchestra 的隔离 Python 以验证跨发行包契约')
    cfg = tmp_path / 'example.json'
    cfg.write_text(json.dumps({
        'settings': {'env_file': ''}, 'providers': {}, 'model_aliases': {},
        'execution_targets': {'local-demo': {'agent': 'claude_code', 'gateway': 'claude-native',
                              'model': 'fixture-model', 'account': {'mode': 'configured', 'ref': 'claude-code'},
                              'provider': None}}, 'model_pools': {'agentos-subordinate': ['local-demo']},
    }))
    producer = '''from orchestra.config import GatewayConfig
from orchestra.execution_catalog import execution_catalog
import sys,json
print(json.dumps(execution_catalog(GatewayConfig.load(sys.argv[1]),source='running')))
'''
    data = subprocess.check_output([python, '-I', '-c', producer, str(cfg)], timeout=10)
    catalog = json.loads(data)
    assert catalog['targets'][0]['available'], '目录检查需要 PATH 中的原生 CLI；不会启动它'
    manager = Manager()
    item = manager.item
    item['version'] = 'fixture'
    item['source']['deployment'].update(python=python, config=str(cfg), runtime={
        'module': 'orchestra.cli', 'arguments': ['sub', '--dispatch-plan', '--config', '{config}',
                                                '--cwd', '{cwd}', '--timeout', '{timeout}',
                                                '--gateway-url', '{gateway_url}']})
    monkeypatch.setattr(PluginManager, 'get', lambda self, name: manager.get(name))
    monkeypatch.setattr(plugin_targets, '_get', lambda base, path: catalog)
    source = tmp_path / 'source'
    source.mkdir()
    with Platform(tmp_path / 'state', runtime_factory=deployment.runtime_for) as api:
        task = api.tasks.create(api.workspaces.attach(source).id, 'offline plan', acceptance=['inspect only'])
        run = api.run_orchestra(task.id, TaskFeatures(), sub='local-demo')
        plan = json.loads((Path(api.store.home) / 'runs' / run.id / 'stdout.jsonl').read_text())
        assert plan['order'] == ['local-demo'] and plan['executed'] is False
        assert plan['targets'][0]['requested_model'] == 'fixture-model'
        assert api.execution.attempt_for(run.id).run_id == run.id
        assert api.tasks.get(task.id).status != 'succeeded'


def test_unsupported_task_cannot_be_available(catalog):
    catalog['targets'][0].update(task_supported=False,reason_code='executor_unavailable')
    result=plugin_targets.project(catalog)
    assert result['targets'][0]['available'] is False
    assert result['default_pool']['available'] is False
    assert 'Super' in result['targets'][0]['reason']


@pytest.mark.parametrize('change', ['duplicate','missing-id','wrong-boolean','unknown-pool-member'])
def test_malformed_targets_fail_closed(catalog, change):
    if change=='duplicate':catalog['targets'].append(deepcopy(catalog['targets'][0]))
    elif change=='missing-id':catalog['targets'][0].pop('id')
    elif change=='wrong-boolean':catalog['targets'][0]['available']='true'
    else:catalog['default_pool']['targets']=['not-in-catalog']
    with pytest.raises(plugin_targets.TargetCatalogError):
        plugin_targets.project(catalog)


def test_fetch_uses_only_deployed_plugin_endpoint(catalog, monkeypatch):
    calls=[]
    monkeypatch.setattr(plugin_targets,'_get',lambda base,path: calls.append((base,path)) or catalog)
    assert plugin_targets.describe(Manager(),'orchestra')['targets']
    assert calls==[('http://127.0.0.1:18999','/v1/execution-targets')]


@pytest.mark.parametrize('state', ['disabled','no-grants','no-deployment','off','external-url'])
def test_invalid_plugin_state_does_not_fetch(catalog, monkeypatch, state):
    manager=Manager()
    if state=='disabled':manager.item['enabled']=False
    elif state=='no-grants':manager.item['granted_permissions']=[]
    elif state=='no-deployment':manager.item['source']={}
    elif state=='off':manager.item['source']['deployment']['service_state']['status']='off'
    else:manager.item['source']['deployment']['service_state']['url']='https://example.com'
    def forbidden(*args):raise AssertionError('must not fetch')
    monkeypatch.setattr(plugin_targets,'_get',forbidden)
    with pytest.raises(plugin_targets.TargetCatalogError):
        plugin_targets.describe(manager,'orchestra')


@pytest.mark.parametrize('failure,status', [(HTTPError('http://127.0.0.1',404,'not-found',{},None),409),
                                            (URLError('synthetic-secret'),503)])
def test_unsupported_or_offline_has_actionable_safe_error(monkeypatch, failure, status):
    def fail(*args):raise failure
    monkeypatch.setattr(plugin_targets,'_get',fail)
    with pytest.raises(plugin_targets.TargetCatalogError) as error:
        plugin_targets.describe(Manager(),'orchestra')
    assert error.value.status==status and 'synthetic-secret' not in str(error.value)


def test_actual_http_has_no_platform_credentials_and_bypasses_proxy(catalog, monkeypatch):
    calls=[]
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            calls.append((self.path,self.headers.get('Authorization'),self.headers.get('Cookie')))
            data=json.dumps(catalog).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(data)
        def log_message(self,*args):pass
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    monkeypatch.setenv('HTTP_PROXY','http://127.0.0.1:1')
    try:
        result=plugin_targets.describe(Manager(f'http://127.0.0.1:{server.server_port}'),'orchestra')
        assert result['executed'] is False
        assert calls==[('/v1/execution-targets',None,None)]
    finally:
        server.shutdown();server.server_close();thread.join(timeout=5)


@pytest.mark.parametrize('explicit', [False, True])
def test_run_parameters_reach_actual_child_process(tmp_path, explicit):
    import sys
    from praxismesh.runtime import ProcessRuntime, register_runtime, unregister_runtime
    project=tmp_path/'project';project.mkdir()
    (project/'.praxismesh.toml').write_text('model="project-target"\ntimeout=37\n')
    class Fixture(ProcessRuntime):
        name='parameter-fixture'
        def command(self, request):
            script=('import json,pathlib,sys; sys.stdin.read(); '
                    'pathlib.Path("parameters.json").write_text(json.dumps(sys.argv[1:])); '
                    'print(json.dumps({"status":"success","native_exit_code":0,"response":"synthetic-only"}))')
            return [sys.executable,'-I','-c',script,request.model or '',str(request.timeout)]
    register_runtime('parameter-fixture',lambda home: Fixture(home))
    try:
        with TestClient(create_app(tmp_path/'state',token='synthetic-only'),base_url='http://127.0.0.1:8766',
                        headers={'Authorization':'Bearer synthetic-only'}) as client:
            workspace=client.post('/api/workspaces',json={'path':str(project)}).json()
            task=client.post('/api/tasks',json={'workspace_id':workspace['id'],'goal':'参数传递',
                                              'acceptance':['调用方检查参数文件']}).json()
            body={'runtime':'parameter-fixture'}
            if explicit:body.update(model='selected-target-id',timeout=23)
            result=client.post(f"/api/tasks/{task['id']}/runs",json=body)
            assert result.status_code==200,result.text
            values=json.loads((project/'parameters.json').read_text())
            assert values[0]==('selected-target-id' if explicit else 'project-target')
            assert float(values[1])==(23 if explicit else 37)
            assert client.get('/api/tasks',params={'workspace_id':workspace['id']}).json()['tasks'][0]['status']!='succeeded'
    finally:
        unregister_runtime('parameter-fixture')


def test_api_and_run_parameters_keep_project_defaults(tmp_path, monkeypatch, catalog):
    calls=[]
    def describe(manager, plugin_id):
        calls.append(plugin_id)
        return plugin_targets.project(catalog)
    monkeypatch.setattr(plugin_targets,'describe',describe)
    with TestClient(create_app(tmp_path,token='synthetic-only'),base_url='http://127.0.0.1:8766',
                    headers={'Authorization':'Bearer synthetic-only'}) as client:
        result=client.get('/api/plugins/orchestra/execution-targets')
        assert result.status_code==200 and result.json()['source']=='running'
    assert calls==['orchestra']
    assert RunInput(runtime='orchestra',model='configured-target').timeout is None
    assert RunInput(runtime='orchestra',timeout=23).timeout==23
    for bad in (0,-1,86401,float('nan')):
        with pytest.raises(ValueError):RunInput(runtime='orchestra',timeout=bad)
