import copy
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from machinepilot.api.server import create_app
from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.registry import Registry, atomic_yaml
from machinepilot.layout import Layout
from machinepilot.runtime_providers.configuration import validate

VALID = {
    'providers': {'local': {'kind': 'ollama', 'model': 'fixture-model'}},
    'runtimes': {'reader': {'kind': 'microagent', 'provider': 'local'}},
}
INVALID = [
    pytest.param(None, id='null-document'),
    pytest.param([], id='list-document'),
    pytest.param({'runtimes': {}}, id='missing-providers'),
    pytest.param({'runtimes': [], 'providers': {}}, id='list-runtimes'),
    pytest.param({'runtimes': {}, 'providers': []}, id='list-providers'),
    pytest.param({'runtimes': {'reader': {'kind': 'microagent', 'provider': 'missing'}}, 'providers': {}}, id='missing-provider'),
    pytest.param({'runtimes': {}, 'providers': {'local': {'kind': 'invalid-provider'}}}, id='unknown-provider-kind'),
    pytest.param({'runtimes': {'reader': {'kind': 'external', 'argv': ['fixture'], 'provider': 'local'}},
                  'providers': {'local': {'kind': 'ollama'}}}, id='unsupported-provider-mapping'),
    pytest.param({'runtimes': {}, 'providers': {'local': {'kind': 'ollama', 'api_key': 'fixture-not-a-real-secret'}}}, id='plaintext-provider-key'),
    pytest.param({'runtimes': {'reader': {'kind': 'external', 'argv': ['fixture'],
                                         'config': {'headers': [{'token': 'fixture-not-a-real-secret'}]}}},
                  'providers': {}}, id='nested-plaintext-key'),
]


@pytest.mark.parametrize('value', INVALID)
def test_runtime_read_and_write_share_validation(tmp_path, value):
    registry = Registry(Layout.resolve(tmp_path / 'control'))
    registry.save_runtimes(copy.deepcopy(VALID))
    path = registry.layout.paths.config / 'runtimes.yaml'
    before = path.read_bytes()
    with pytest.raises((ConfigError, ValidationError)):
        registry.save_runtimes(value)
    assert path.read_bytes() == before
    atomic_yaml(path, value)
    invalid_bytes = path.read_bytes()
    with pytest.raises((ConfigError, ValidationError)):
        registry.runtimes()
    assert path.read_bytes() == invalid_bytes


def test_manual_runtime_configuration_uses_same_defaults_as_saved_configuration(tmp_path):
    registry = Registry(Layout.resolve(tmp_path / 'control'))
    path = registry.layout.paths.config / 'runtimes.yaml'
    atomic_yaml(path, VALID)
    original = path.read_bytes()
    expected = validate(copy.deepcopy(VALID))
    assert registry.runtimes() == expected
    assert path.read_bytes() == original
    registry.save_runtimes(copy.deepcopy(VALID))
    assert registry.runtimes() == expected


def test_missing_runtime_configuration_is_empty_without_creating_a_file(tmp_path):
    registry = Registry(Layout.resolve(tmp_path / 'control'))
    assert registry.runtimes() == {'runtimes': {}, 'providers': {}}
    assert not (registry.layout.paths.config / 'runtimes.yaml').exists()


def test_runtime_identifiers_must_be_strings():
    with pytest.raises(ConfigError):
        validate({'runtimes': {}, 'providers': {1: {'kind': 'ollama'}}})


@pytest.mark.parametrize('value', [None, {'runtimes': [], 'providers': {}},
                                 {'runtimes': {'reader': {'kind': 'microagent', 'provider': 'missing'}}, 'providers': {}}])
def test_invalid_runtime_file_can_be_repaired_through_api(tmp_path, value):
    service = Application(Layout.resolve(tmp_path / 'control'))
    path = service.layout.paths.config / 'runtimes.yaml'
    atomic_yaml(path, value)
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        invalid = client.get('/api/runtimes')
        assert invalid.status_code == 400, invalid.text
        assert 'error' in invalid.json()
        assert client.get('/api/resources').json() == {'resources': []}
        token = client.get('/api/session').json()['csrf_token']
        repaired = client.put('/api/runtimes', json=VALID,
                              headers={'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token})
        assert repaired.status_code == 200, repaired.text
        assert repaired.json()['runtimes']['reader']['provider'] == 'local'
        assert client.get('/api/runtimes').status_code == 200


def test_cli_can_replace_invalid_runtime_file_with_valid_configuration(tmp_path):
    registry = Registry(Layout.resolve(tmp_path / 'control'))
    atomic_yaml(registry.layout.paths.config / 'runtimes.yaml', None)
    source = tmp_path / 'replacement.json'
    source.write_text(json.dumps(VALID), encoding='utf-8')
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
    result = subprocess.run(
        [sys.executable, '-m', 'machinepilot', '--home', str(tmp_path / 'control'),
         'console', 'set-runtimes', '--file', str(source)],
        capture_output=True, text=True, env=env, timeout=20, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)['runtimes']['reader']['provider'] == 'local'
    assert registry.runtimes() == validate(copy.deepcopy(VALID))


def test_runtime_api_never_returns_plaintext_credentials_from_manual_config(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    value = copy.deepcopy(VALID)
    value['providers']['local']['api_key'] = 'fixture-not-a-real-secret'
    atomic_yaml(service.layout.paths.config / 'runtimes.yaml', value)
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        response = client.get('/api/runtimes')
        assert response.status_code == 400, response.text
        assert '凭据引用' in response.json()['error']
        assert 'fixture-not-a-real-secret' not in response.text
