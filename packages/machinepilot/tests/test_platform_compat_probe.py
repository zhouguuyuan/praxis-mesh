from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import json
import threading
import tempfile
from pathlib import Path
import pytest

from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.core.application import Application
from machinepilot.config import atomic_json
from machinepilot.layout import Layout
from test_platform_api import mutation
from test_platform_execution import wait


@pytest.fixture
def cache_root():
    with tempfile.TemporaryDirectory(prefix='.mach-enroll-fixture-',dir=Path.home()) as directory:
        root=Path(directory)/'cache';root.mkdir()
        yield root


def test_legacy_clean_state_page_validation_and_real_enroll(tmp_path,cache_root):
    app=Application(Layout.resolve(tmp_path/'control'))
    atomic_json(app.layout.clean_config,{'version':1,'policies':[]})
    root=cache_root
    with TestClient(create_app(application=app),base_url='http://127.0.0.1') as client:
        state=client.get('/api/state')
        assert state.status_code==200,state.text
        assert state.json()['registry']['policies']==[]
        token=state.json()['token']
        headers={'Origin':'http://127.0.0.1','X-TC-Token':token,'Content-Type':'application/json'}
        assert client.post('/api/toggle',headers=headers,json={}).status_code==400
        assert client.post('/api/enroll',json={'root':str(root)}).status_code==403
        assert client.post('/api/resources',headers=headers,json={'resource':{}}).status_code==403
        page=client.get('/legacy/clean')
        assert page.status_code==200 and '清理工作台' in page.text
        assert "script-src 'unsafe-inline'" in page.headers['content-security-policy']
        assert "script-src 'self'" in client.get('/resources').headers['content-security-policy']
        result=client.post('/api/enroll',headers=headers,json={'root':str(root),'register':True})
        assert result.status_code==202,result.text
        actual=wait(app.layout,result.json()['run_id'])
        assert actual['status']=='success',actual
        state=client.get('/api/state').json()
        assert state['job']['status']=='finished',state
        assert len(state['registry']['policies'])==1 and state['registry']['policies'][0]['enabled'] is False
        assert app.resources()[0]['origin']=='existing-engine'


def test_provider_probe_never_generates_and_stale_config_is_unverified(tmp_path):
    seen=[]
    class Handler(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append(('GET',self.path))
            raw=json.dumps({'object':'list','data':[{'id':'fixture-model','object':'model','created':0,'owned_by':'fixture'}]}).encode()
            self.send_response(200);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw)
        def do_POST(self):
            seen.append(('POST',self.path));self.send_error(405)
    server=ThreadingHTTPServer(('127.0.0.1',0),Handler);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    app=Application(Layout.resolve(tmp_path/'control'))
    try:
        configuration={'providers':{'fixture':{'kind':'openai-compatible','base_url':'http://127.0.0.1:'+str(server.server_port)+'/v1','model':'fixture-model'}},'runtimes':{}}
        app.registry.save_runtimes(configuration)
        with TestClient(create_app(application=app),base_url='http://127.0.0.1') as client:
            headers=mutation(client)
            assert client.post('/api/providers/fixture/probe',headers=headers,json={'network_check':False}).status_code==422
            response=client.post('/api/providers/fixture/probe',headers=headers,json={'network_check':True})
            assert response.status_code==200 and response.json()['status']=='reachable',response.text
            assert response.json()['generation_requested'] is False
            assert seen==[('GET','/v1/models')]
            assert client.get('/api/runtimes').json()['probes']['fixture']['configured_model_listed'] is True
            configuration['providers']['fixture']['model']='changed-model';app.registry.save_runtimes(configuration)
            assert client.get('/api/runtimes').json()['probes']['fixture']['status']=='unverified'
    finally:server.shutdown();server.server_close();thread.join(timeout=2)
