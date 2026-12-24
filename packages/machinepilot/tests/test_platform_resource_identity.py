import copy

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from machinepilot.api.server import create_app
from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.models import Resource
from machinepilot.core.registry import Registry, atomic_yaml
from machinepilot.layout import Layout

BASE = {'id': 'host', 'name': '主机健康', 'plugin': 'smart-health'}


@pytest.mark.parametrize('name', [' ', '\t\n', '　', '  '])
def test_resource_name_rejects_whitespace_only(name):
    with pytest.raises(ValidationError):
        Resource.model_validate({**BASE, 'name': name})


def test_nonblank_resource_name_is_preserved_verbatim():
    name = '  我的主机健康  '
    assert Resource.model_validate({**BASE, 'name': name}).name == name


def test_resource_file_cannot_impersonate_another_id_or_be_overwritten(tmp_path):
    registry = Registry(Layout.resolve(tmp_path / 'control'))
    original = registry.save(BASE, create=True).model_dump(mode='json')
    path = registry.filename('host')
    renamed = {**original, 'id': 'other'}
    atomic_yaml(path, renamed)
    before = path.read_bytes()
    with pytest.raises(ConfigError, match='host.yaml'):
        registry.get('host')
    with pytest.raises(ConfigError, match='id'):
        registry.list()
    with pytest.raises(ConfigError, match='id'):
        registry.save({**original, 'name': '不应写入'}, expected_revision=original['revision'])
    assert path.read_bytes() == before
    assert not registry.filename('other').exists()


@pytest.mark.parametrize('name', [' ', '　'])
def test_api_rejects_blank_names_without_creating_or_updating_resources(tmp_path, name):
    service = Application(Layout.resolve(tmp_path / 'control'))
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        token = client.get('/api/session').json()['csrf_token']
        headers = {'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token}
        rejected = client.post('/api/resources', headers=headers, json={'resource': {**BASE, 'name': name}})
        assert rejected.status_code == 422, rejected.text
        assert 'body.resource.name' in rejected.json()['details']
        assert not service.registry.filename('host').exists()
        created = client.post('/api/resources', headers=headers, json={'resource': BASE})
        assert created.status_code == 200, created.text
        saved = created.json()
        path = service.registry.filename('host')
        before = path.read_bytes()
        invalid = {**saved, 'name': name}
        rejected = client.post('/api/resource/host/save', headers=headers,
                               json={'resource': invalid, 'revision': saved['revision']})
        assert rejected.status_code == 422, rejected.text
        assert path.read_bytes() == before
        corrected = client.post('/api/resource/host/save', headers=headers,
                                json={'resource': {**saved, 'name': '修正后的名称'}, 'revision': saved['revision']})
        assert corrected.status_code == 200, corrected.text
        assert corrected.json()['revision'] == saved['revision'] + 1


def test_api_reports_mismatched_resource_file_and_recovers_without_restart(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    original = service.save(copy.deepcopy(BASE), create=True)
    path = service.registry.filename('host')
    atomic_yaml(path, {**original, 'id': 'other'})
    before = path.read_bytes()
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        for endpoint in ('/api/resources', '/api/metrics/host'):
            rejected = client.get(endpoint)
            assert rejected.status_code == 400, rejected.text
            assert 'host.yaml' in rejected.json()['error']
            assert 'id' in rejected.json()['error']
        token = client.get('/api/session').json()['csrf_token']
        rejected = client.post('/api/resource/host/enabled', json={'enabled': False, 'revision': original['revision']},
                               headers={'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token})
        assert rejected.status_code == 400, rejected.text
        assert path.read_bytes() == before
        atomic_yaml(path, original)
        recovered = client.get('/api/resources')
        assert recovered.status_code == 200, recovered.text
        assert [value['id'] for value in recovered.json()['resources']] == ['host']
        assert recovered.json()['resources'][0]['enabled'] is False
