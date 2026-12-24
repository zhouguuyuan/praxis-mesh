import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.registry import read_yaml
from machinepilot.layout import Layout


@pytest.mark.parametrize('text', [
    'policy: [\n', 'value: !unknown data\n', 'value: &loop {again: *loop}\n', 'value: &loop [*loop]\n',
    pytest.param('value: ' + '[' * 1200 + ']' * 1200, id='deep-nesting'),
])
def test_invalid_yaml_is_a_configuration_error(tmp_path, text):
    path = tmp_path / 'invalid.yaml'
    path.write_text(text, encoding='utf-8')
    with pytest.raises(ConfigError, match='YAML'):
        read_yaml(path)


def test_yaml_rejects_invalid_encoding(tmp_path):
    path = tmp_path / 'invalid.yaml'
    path.write_bytes(b'name: \xff\n')
    with pytest.raises(ConfigError, match='UTF-8'):
        read_yaml(path)


def test_yaml_rejects_oversized_input_before_decoding(tmp_path):
    path = tmp_path / 'large.yaml'
    path.write_bytes(b'\xff' * (2 * 1024 * 1024 + 1))
    with pytest.raises(ConfigError, match='超过'):
        read_yaml(path)


def test_yaml_alias_expansion_is_bounded(tmp_path):
    path = tmp_path / 'aliases.yaml'
    rows = ['a0: &a0 [0, 0]']
    rows.extend(f'a{i}: &a{i} [*a{i - 1}, *a{i - 1}]' for i in range(1, 20))
    path.write_text('\n'.join(rows), encoding='utf-8')
    with pytest.raises(ConfigError, match='展开.*超过'):
        read_yaml(path)


def test_yaml_shared_aliases_and_unicode_remain_supported(tmp_path):
    path = tmp_path / 'valid.yaml'
    path.write_text('name: 健康检查\npolicy: &policy {threshold: 80}\ncopy: *policy\n', encoding='utf-8')
    assert read_yaml(path) == {'name': '健康检查', 'policy': {'threshold': 80}, 'copy': {'threshold': 80}}


@pytest.mark.parametrize('text', ['value: .nan\n', 'value: .inf\n', 'date: 2026-12-10\n'])
def test_yaml_still_requires_finite_json_data(tmp_path, text):
    path = tmp_path / 'non-json.yaml'
    path.write_text(text, encoding='utf-8')
    with pytest.raises(ConfigError, match='JSON'):
        read_yaml(path)


def test_malformed_yaml_returns_actionable_api_error_and_recovers(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    resources = service.registry.directory
    resources.mkdir(parents=True)
    path = resources / 'host.yaml'
    path.write_text('policy: [\n', encoding='utf-8')
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        response = client.get('/api/resources')
        assert response.status_code == 400, response.text
        assert 'YAML' in response.json()['error']
        assert 'host.yaml' in response.json()['error']
        path.write_text('id: host\nname: 健康检查\nplugin: smart-health\n', encoding='utf-8')
        recovered = client.get('/api/resources')
        assert recovered.status_code == 200
        assert recovered.json()['resources'][0]['id'] == 'host'


def test_malformed_yaml_cli_reports_error_without_traceback(tmp_path):
    path = tmp_path / 'invalid.yaml'
    path.write_text('policy: [\n', encoding='utf-8')
    env = {**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')}
    result = subprocess.run(
        [sys.executable, '-m', 'machinepilot', '--home', str(tmp_path / 'control'),
         'resource', 'create', '--file', str(path)],
        capture_output=True, text=True, env=env, timeout=20, check=False,
    )
    assert result.returncode != 0
    error = json.loads(result.stdout)
    assert error['status'] == 'failed'
    assert 'YAML' in error['error']
    assert 'Traceback' not in result.stderr
    assert not (tmp_path / 'control/config/resources').exists()
