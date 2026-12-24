"""界面设置的读写契约、故障恢复与拒绝输入脱敏。"""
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
from machinepilot.core.registry import atomic_yaml
from machinepilot.layout import Layout

VALID = {'theme': 'dark', 'notifications': False, 'locale': 'zh-CN'}
INVALID = [
    None, [], 'invalid-settings', {}, {'theme': 'system'},
    {**VALID, 'theme': 'fixture-rejected-value'},
    {**VALID, 'theme': []}, {**VALID, 'notifications': 'false'},
    {**VALID, 'notifications': 0}, {**VALID, 'locale': 'en-US'},
    {**VALID, 'unknown': 'fixture-rejected-value'},
]


@pytest.mark.parametrize('value', INVALID)
def test_settings_read_and_save_share_validation_and_preserve_file(tmp_path, value):
    service = Application(Layout.resolve(tmp_path / 'control'))
    path = service.layout.paths.config / 'settings.yaml'
    try:
        service.save_settings(copy.deepcopy(VALID))
        original = path.read_bytes()
        with pytest.raises((ConfigError, ValidationError)):
            service.save_settings(copy.deepcopy(value))
        assert path.read_bytes() == original
        atomic_yaml(path, value)
        invalid = path.read_bytes()
        with pytest.raises((ConfigError, ValidationError)):
            service.settings()
        assert path.read_bytes() == invalid
    finally:
        service.close()


def test_missing_settings_use_defaults_without_creating_file(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    try:
        assert service.settings()['preferences'] == {**VALID, 'theme': 'system'}
        assert not (service.layout.paths.config / 'settings.yaml').exists()
    finally:
        service.close()


def test_optional_locale_is_normalized_on_read_and_save_without_read_rewrite(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    path = service.layout.paths.config / 'settings.yaml'
    value = {'theme': 'dark', 'notifications': False}
    try:
        atomic_yaml(path, value)
        before = path.read_bytes()
        assert service.settings()['preferences'] == VALID
        assert path.read_bytes() == before
        assert service.save_settings(value)['preferences'] == VALID
    finally:
        service.close()


def test_invalid_manual_settings_can_be_repaired_through_api(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    path = service.layout.paths.config / 'settings.yaml'
    atomic_yaml(path, None)
    before = path.read_bytes()
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        response = client.get('/api/settings')
        assert response.status_code == 422, response.text
        assert client.get('/api/resources').status_code == 200
        token = client.get('/api/session').json()['csrf_token']
        headers = {'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token}
        invalid = client.put('/api/settings', json={**VALID, 'theme': 'fixture-rejected-value'}, headers=headers)
        assert invalid.status_code == 422, invalid.text
        assert 'theme' in invalid.json()['details']
        assert 'fixture-rejected-value' not in invalid.text
        assert path.read_bytes() == before
        assert client.put('/api/settings', json=VALID, headers=headers).status_code == 200
        assert client.get('/api/settings').json()['preferences'] == VALID


def cli(tmp_path, *arguments):
    return subprocess.run(
        [sys.executable, '-m', 'machinepilot', '--home', str(tmp_path / 'control'), *arguments],
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')},
        capture_output=True, text=True, timeout=20, check=False,
    )


def test_cli_invalid_settings_are_sanitized_and_can_be_repaired(tmp_path):
    path = tmp_path / 'control/config/settings.yaml'
    atomic_yaml(path, None)
    before = path.read_bytes()
    unreadable = cli(tmp_path, 'console', 'settings')
    assert unreadable.returncode == 1 and 'Traceback' not in unreadable.stderr
    assert json.loads(unreadable.stdout)['status'] == 'failed'
    source = tmp_path / 'settings.json'
    source.write_text(json.dumps({**VALID, 'theme': ['fixture-rejected-value']}))
    failed = cli(tmp_path, 'console', 'set-settings', '--file', str(source))
    assert failed.returncode == 1
    assert 'Traceback' not in failed.stderr
    assert 'fixture-rejected-value' not in failed.stdout + failed.stderr
    assert 'theme' in json.loads(failed.stdout)['error']
    assert path.read_bytes() == before
    source.write_text(json.dumps(VALID))
    repaired = cli(tmp_path, 'console', 'set-settings', '--file', str(source))
    assert repaired.returncode == 0, repaired.stdout + repaired.stderr
    assert json.loads(repaired.stdout)['preferences'] == VALID
    assert json.loads(cli(tmp_path, 'console', 'settings').stdout)['preferences'] == VALID


def test_cli_resource_validation_does_not_echo_rejected_permission(tmp_path):
    source = tmp_path / 'resource.json'
    source.write_text(json.dumps({'id': 'private', 'name': '脱敏测试', 'plugin': 'smart-health',
                                  'permissions': {'write': 'fixture-rejected-value'}}))
    failed = cli(tmp_path, 'resource', 'create', '--file', str(source))
    assert failed.returncode == 1
    assert 'Traceback' not in failed.stderr
    assert 'fixture-rejected-value' not in failed.stdout + failed.stderr
    assert 'permissions.write' in json.loads(failed.stdout)['error']
    assert not (tmp_path / 'control/config/resources/private.yaml').exists()


def test_cli_runtime_validation_does_not_echo_credentials_in_rejected_url(tmp_path):
    source = tmp_path / 'runtimes.json'
    source.write_text(json.dumps({'runtimes': {}, 'providers': {'local': {
        'kind': 'openai-compatible', 'model': 'fixture-model',
        'base_url': 'http://{}:{}@127.0.0.1:11434/v1'.format('user', 'fixture-rejected-value'),
    }}}))
    failed = cli(tmp_path, 'console', 'set-runtimes', '--file', str(source))
    assert failed.returncode == 1
    assert 'Traceback' not in failed.stderr
    assert 'fixture-rejected-value' not in failed.stdout + failed.stderr
    assert 'base_url' in json.loads(failed.stdout)['error']
