"""Workbench → fixed local candidate API, without production configuration/models."""
import json
import threading
from contextlib import contextmanager
from copy import deepcopy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from fastapi.testclient import TestClient

from praxismesh import gateway_management as management
from praxismesh.server import create_app

SECRET = 'fixture-private-config-never-project'
REVISION = 'a' * 64


def configuration():
    snapshot = {'providers': [], 'execution_targets': [
        {'id': 'native', 'model': 'native-model', 'provider': None, 'agent': 'agy', 'account': SECRET},
        {'id': 'api', 'model': 'api-model', 'provider': 'channel-a', 'agent': 'claude_code', 'key': SECRET},
        {'id': 'official', 'model': 'native-session-model', 'provider': None, 'agent': 'claude_code',
         'channel': 'claude-official', 'capabilities': ['native_session', SECRET]},
        {'id': 'official-task', 'model': 'native-task-model', 'provider': None, 'agent': 'claude_code',
         'channel': 'claude-official', 'capabilities': ['native_session', 'native_task', SECRET]},
    ], 'model_pools': {'agentos-superior': ['api'], 'agentos-subordinate': ['native', 'api']}}
    return {'revision': REVISION, 'running': deepcopy(snapshot), 'candidate': deepcopy(snapshot),
            'raw_config': SECRET, 'candidate_error': None}


@contextmanager
def upstream(*, put_status=200, redirect=False):
    calls = []
    state = configuration()
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            calls.append((self.command, self.path, dict(self.headers), None))
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(state).encode())

        def do_PUT(self):
            body = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
            calls.append((self.command, self.path, dict(self.headers), body))
            self.send_response(302 if redirect else put_status)
            if redirect:
                self.send_header('Location', '/must-not-follow')
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            if put_status == 200 and not redirect:
                state['candidate']['model_pools'][body['pool']] = body['targets']
                state['revision'] = 'b' * 64
                self.wfile.write(json.dumps(state | {'saved': True, 'published': False}).encode())
            else:
                self.wfile.write(json.dumps({'detail': SECRET}).encode())
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f'http://127.0.0.1:{server.server_port}', calls, state
    finally:
        server.shutdown()
        server.server_close()
        worker.join(timeout=3)


def test_projection_and_candidate_save_preserve_running_and_native_targets():
    with upstream() as (url, calls, state):
        data = management.describe(url)
        assert SECRET not in json.dumps(data)
        assert [pool['label'] for pool in data['pools']] == ['Super', 'Sub']
        assert data['catalog'][-1]['channel'] == 'claude-official'
        assert data['catalog'][-2]['capabilities'] == ['native_session']
        assert data['catalog'][-1]['capabilities'] == ['native_session', 'native_task']
        result = management.replace_pool(url, pool='sub', targets=['api', 'native'], revision=REVISION)
        assert result['saved'] is True and result['published'] is False
        assert result['pending_changes'] is True
        assert result['pools'][1]['candidate'] == ['api', 'native']
        assert state['running']['model_pools']['agentos-subordinate'] == ['native', 'api']
        assert calls[-1][1] == '/admin/model-config/pools'
        assert calls[-1][3] == {'pool': 'agentos-subordinate', 'targets': ['api', 'native'], 'revision': REVISION}
        assert all('Authorization' not in c[2] and 'Cookie' not in c[2] for c in calls)
        assert SECRET not in json.dumps(result)


@pytest.mark.parametrize('pool,targets,revision', [
    ('other', ['api'], REVISION), ('sub', [], REVISION), ('sub', ['api', 'api'], REVISION),
    ('sub', ['api'], 'invalid'), ('sub', ['missing'], REVISION), ('sub', ['official'], REVISION),
])
def test_bad_edits_never_reach_write_endpoint(pool, targets, revision):
    with upstream() as (url, calls, _):
        with pytest.raises(management.GatewayManagementError) as raised:
            management.replace_pool(url, pool=pool, targets=targets, revision=revision)
        assert raised.value.status == 422
        assert all(call[0] == 'GET' for call in calls)


@pytest.mark.parametrize('status,redirect,expected', [(409, False, 409), (422, False, 422), (200, True, 502), (500, False, 502)])
def test_rejection_conflict_and_redirect_are_safe_not_retried(status, redirect, expected):
    with upstream(put_status=status, redirect=redirect) as (url, calls, _):
        with pytest.raises(management.GatewayManagementError) as raised:
            management.replace_pool(url, pool='sub', targets=['api'], revision=REVISION)
        assert raised.value.status == expected
        assert SECRET not in str(raised.value)
        assert len([c for c in calls if c[0] == 'PUT']) == 1
        assert all(c[1] != '/must-not-follow' for c in calls)


def test_unconfigured_never_makes_requests(monkeypatch):
    monkeypatch.setattr(management, '_get', lambda *_: pytest.fail('unexpected egress'))
    assert management.describe(None)['configured'] is False
    with pytest.raises(management.GatewayManagementError):
        management.replace_pool(None, pool='sub', targets=['api'], revision=REVISION)


def test_native_task_capability_allows_sub_without_starting_a_session():
    with upstream() as (url, calls, _):
        result = management.replace_pool(url, pool='sub', targets=['official-task'], revision=REVISION)
        assert result['pools'][1]['candidate'] == ['official-task']
        assert result['pools'][1]['running'] == ['native', 'api']
        assert all(call[1] in {'/admin/model-config', '/admin/model-config/pools'} for call in calls)


def test_stale_revision_rejected_before_write():
    with upstream() as (url, calls, _):
        with pytest.raises(management.GatewayManagementError) as raised:
            management.replace_pool(url, pool='super', targets=['native'], revision='c' * 64)
        assert raised.value.status == 409
        assert all(call[0] == 'GET' for call in calls)


def test_real_platform_auth_and_same_origin_guard_candidate_edit(tmp_path):
    with upstream() as (url, calls, _):
        app = create_app(tmp_path, token='fixture-platform-only', gateway_url=url)
        with TestClient(app, base_url='http://127.0.0.1:8766') as client:
            body = {'pool': 'super', 'targets': ['native'], 'revision': REVISION}
            assert client.get('/api/gateway/pools').status_code == 401
            assert client.put('/api/gateway/pools', json=body).status_code == 401
            auth = {'Authorization': 'Bearer fixture-platform-only'}
            assert client.put('/api/gateway/pools', headers=auth | {'Origin': 'http://evil.test'}, json=body).status_code == 403
            assert calls == []
            assert client.get('/api/gateway/pools', headers=auth).status_code == 200
            response = client.put('/api/gateway/pools', headers=auth, json=body)
            assert response.status_code == 200
            assert response.json()['published'] is False
            assert all('Authorization' not in call[2] and 'Cookie' not in call[2] for call in calls)
