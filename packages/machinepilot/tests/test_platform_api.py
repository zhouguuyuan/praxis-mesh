from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.config import atomic_json
from machinepilot.core.application import Application
from machinepilot.layout import Layout


def client_at(tmp_path):
    service=Application(Layout.resolve(tmp_path/'control'))
    return service,TestClient(create_app(application=service),base_url='http://127.0.0.1')


def mutation(client):
    return {'Origin':'http://127.0.0.1','X-Mach-CSRF':client.get('/api/session').json()['csrf_token']}


def test_boundaries_and_empty_platform(tmp_path):
    _service,client=client_at(tmp_path)
    with client:
        assert client.get('/api/resources').json()=={'resources':[]}
        assert len(client.get('/api/plugins').json()['plugins'])==8
        for host in ('malicious.example', '127.0.0.1:65536', '127.0.0.1:not-a-port'):
            assert client.get('/api/plugins',headers={'Host':host}).status_code==403
        assert client.get('/api/session',headers={'Origin':'https://evil.example'}).status_code==403
        assert client.post('/api/plugins/smart-health/action',json={'action':'enable'}).status_code==403
        headers=mutation(client)
        assert client.post('/api/plugins/smart-health/action',headers=headers,json={'action':'enable'}).status_code==200
        assert client.post('/api/plugins/smart-health/action',headers=headers,content='x'*(1024*1024+1)).status_code==413
        assert client.get('/api/settings').json()['security']['bind']=='loopback'
        assert client.get('/api/runtimes').json()['harnesses'][0]['live_model_tested'] is False


def test_non_ascii_csrf_is_rejected_without_mutating_plugins(tmp_path):
    service,client=client_at(tmp_path)
    with client:
        for token in (b'\xff', '错误凭据'.encode()):
            response=client.post('/api/plugins/smart-health/action',
                                 headers=[(b'origin',b'http://127.0.0.1'),(b'x-mach-csrf',token)],
                                 json={'action':'enable'})
            assert response.status_code==403,response.text
        plugin=next(p for p in service.catalog.list() if p['id']=='smart-health')
        assert plugin['enabled'] is False


def test_resource_wizard_to_real_health_job(tmp_path):
    service,client=client_at(tmp_path)
    with client:
        headers=mutation(client)
        client.post('/api/plugins/smart-health/action',headers=headers,json={'action':'enable'})
        value={'id':'host','name':'fixture','plugin':'smart-health','policy':{}}
        created=client.post('/api/resources',headers=headers,json={'resource':value})
        assert created.status_code==200,created.text
        saved=created.json();assert not saved['enabled']
        assert client.post('/api/resource/host/enabled',headers=headers,json={'enabled':True,'revision':0}).status_code==400
        enabled=client.post('/api/resource/host/enabled',headers=headers,json={'enabled':True,'revision':1})
        assert enabled.status_code==200,enabled.text
        plan=client.post('/api/resource/host/plan',headers=headers,json={}).json()
        queued=client.post('/api/resource/host/run',headers=headers,json={'plan':plan})
        assert queued.status_code==200,queued.text
        from test_platform_execution import wait
        result=wait(service.layout,queued.json()['run_id'])
        assert result['status']=='success',result
        assert client.get('/api/metrics/host').json()['measurements']
        assert client.get('/api/activity').json()['activity'][0]['resource_id']=='host'
        assert client.get('/api/overview').json()['system']['memory_available_bytes']>0


def test_legacy_views_derive_original_policies_without_second_registry(tmp_path):
    service,client=client_at(tmp_path)
    policy={'id':'cache','name':'缓存','enabled':False,'root':str(tmp_path/'cache'),'kind':'managed_files'}
    atomic_json(service.layout.clean_config,{'policies':[policy]})
    atomic_json(service.layout.git_config/'policy.json',{'paused':False,'repositories':[{'id':'owner/repo','source':str(tmp_path/'repo'),'mode':'review'}]})
    with client:
        values=client.get('/api/resources').json()['resources']
        assert {r['id'] for r in values}=={'clean:cache','git:owner/repo'}
        assert all(r['schedule']['owner']=='systemd' for r in values)
        assert not service.registry.directory.exists()
        blocked=client.post('/api/plugins/smart-git/action',headers=mutation(client),json={'action':'disable'})
        assert blocked.status_code==400 and 'timer' in blocked.json()['error']
        assert service.bridge.get('clean:cache')['policy']==policy


def test_preview_reference_avoids_browser_integer_loss_and_expires(tmp_path):
    from test_platform_execution import resource, wait
    service,client=client_at(tmp_path)
    root=tmp_path/'files';root.mkdir();(root/'a.pdf').write_text('paper')
    resource(service.layout,'smart-organizer',root,{'rules':[{'pattern':'*.pdf','destination':'papers'}]},{'write':True})
    with client:
        headers=mutation(client)
        first=client.post('/api/resource/fixture/plan',headers=headers,json={}).json()
        assert first['actions'][0]['identity'][-1]>2**53
        second=client.post('/api/resource/fixture/plan',headers=headers,json={}).json()
        assert first['preview_id']!=second['preview_id']
        for invalid in ('过期预览','\xff'):
            assert client.post('/api/resource/fixture/run',headers=headers,json={'preview_id':invalid}).status_code==400
        assert client.post('/api/resource/fixture/run',headers=headers,json={'preview_id':first['preview_id']}).status_code==400
        assert client.post('/api/resource/fixture/run',headers=headers,json={}).status_code==400
        mixed=client.post('/api/resource/fixture/run',headers=headers,json={'preview_id':second['preview_id'],'plan':second})
        assert mixed.status_code==400
        # 浏览器只送不透明引用，原始 ns/inode 由后端读取，不经过 JS Number。
        queued=client.post('/api/resource/fixture/run',headers=headers,json={'preview_id':second['preview_id']})
        assert queued.status_code==200,queued.text
        result=wait(service.layout,queued.json()['run_id'])
        assert result['status']=='success',result
        assert (root/'papers/a.pdf').read_text()=='paper'
