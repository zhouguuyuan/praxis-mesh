"""未分类 HTTP 故障返回脱敏 JSON，同时保持现有安全和用户错误契约。"""
import pytest
from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.layout import Layout
from machinepilot.store import BusyError


@pytest.mark.parametrize('error_type', [TypeError, KeyError, ZeroDivisionError])
def test_internal_errors_are_json_sanitized_and_do_not_break_other_pages(tmp_path, monkeypatch, error_type):
    service = Application(Layout.resolve(tmp_path / 'control'))

    def fail():
        raise error_type('fixture-sensitive-marker')

    monkeypatch.setattr(service, 'overview', fail)
    with TestClient(create_app(application=service), base_url='http://127.0.0.1',
                    raise_server_exceptions=False) as client:
        response = client.get('/api/overview')
        assert response.status_code == 500
        assert response.headers['content-type'].startswith('application/json')
        assert 'fixture-sensitive-marker' not in response.text
        assert '本机服务日志' in response.json()['error']
        assert response.headers['cache-control'] == 'no-store'
        assert response.headers['x-content-type-options'] == 'nosniff'
        assert response.headers['referrer-policy'] == 'no-referrer'
        assert "frame-ancestors 'none'" in response.headers['content-security-policy']
        assert client.get('/api/resources').json() == {'resources': []}
        assert client.get('/api/settings').status_code == 200
        monkeypatch.setattr(service, 'overview', lambda: {'recovered': True})
        assert client.get('/api/overview').json() == {'recovered': True}


@pytest.mark.parametrize(('error', 'status'), [
    (ConfigError('修正配置后重试'), 400),
    (BusyError('资源正忙，请稍后重试'), 409),
    (ValueError('格式不正确'), 400),
])
def test_handled_errors_keep_their_status_and_message(tmp_path, monkeypatch, error, status):
    service = Application(Layout.resolve(tmp_path / 'control'))

    def fail():
        raise error

    monkeypatch.setattr(service, 'overview', fail)
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        response = client.get('/api/overview')
        assert response.status_code == status
        assert response.json() == {'error': str(error)}
        assert response.headers['cache-control'] == 'no-store'
        token = client.get('/api/session').json()['csrf_token']
        invalid = client.put('/api/settings', json={'theme': [], 'notifications': False},
                             headers={'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token})
        assert invalid.status_code == 422
        assert 'theme' in invalid.json()['details']


def test_internal_error_is_still_raised_for_server_logging(tmp_path, monkeypatch):
    service = Application(Layout.resolve(tmp_path / 'control'))

    def fail():
        raise TypeError('fixture-sensitive-marker')

    monkeypatch.setattr(service, 'overview', fail)
    with (
        TestClient(create_app(application=service), base_url='http://127.0.0.1') as client,
        pytest.raises(TypeError, match='fixture-sensitive-marker'),
    ):
        client.get('/api/overview')


def test_local_boundary_still_rejects_requests_before_failing_endpoint(tmp_path, monkeypatch):
    service = Application(Layout.resolve(tmp_path / 'control'))
    calls = []

    def fail():
        calls.append(True)
        raise TypeError('fixture-sensitive-marker')

    monkeypatch.setattr(service, 'overview', fail)
    with TestClient(create_app(application=service), base_url='http://127.0.0.1',
                    raise_server_exceptions=False) as client:
        assert client.get('/api/overview', headers={'Host': 'evil.example'}).status_code == 403
        assert client.get('/api/overview', headers={'Origin': 'https://evil.example'}).status_code == 403
        assert calls == []
