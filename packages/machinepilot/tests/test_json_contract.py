"""JSON 数值与 YAML 发布前校验必须维持可读取、失败不覆盖的契约。"""
import json
import math
import os
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.config import ConfigError, parse_json, read_json
from machinepilot.core.application import Application
from machinepilot.core.registry import atomic_yaml, read_yaml
from machinepilot.layout import Layout


@pytest.mark.parametrize('text', ['1e400', '-1e400', '{"value": 1e400}', '[1e400]', 'NaN', 'Infinity'])
def test_json_nonfinite_values_are_rejected(text):
    with pytest.raises(ConfigError, match='数值|有限'):
        parse_json(text)


@pytest.mark.parametrize('text', ['1.25', '1e308', '1e-308', '-0.0'])
def test_finite_json_numbers_remain_supported(text):
    assert math.isfinite(parse_json(text))
    assert parse_json(text) == json.loads(text)


def test_json_file_rejects_overflow_before_consumers(tmp_path):
    source = tmp_path / 'input.json'
    source.write_text('{"value": 1e400}')
    with pytest.raises(ConfigError, match='数值|有限'):
        read_json(source)


@pytest.mark.parametrize('value', [
    {'value': float('inf')}, {'value': float('-inf')}, {'value': float('nan')},
    {'value': date(2026, 12, 10)}, {'value': b'binary'}, {'nested': {1: 'non-string-key'}},
])
def test_unreadable_yaml_is_never_published(tmp_path, value):
    path = tmp_path / 'config.yaml'
    atomic_yaml(path, {'stable': True})
    original = path.read_bytes()
    with pytest.raises(ConfigError):
        atomic_yaml(path, value)
    assert path.read_bytes() == original
    assert read_yaml(path) == {'stable': True}
    assert list(tmp_path.iterdir()) == [path]


def test_recursive_yaml_is_not_published(tmp_path):
    path = tmp_path / 'config.yaml'
    value = {}
    value['again'] = value
    with pytest.raises(ConfigError):
        atomic_yaml(path, value)
    assert not path.exists()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize('aliased', [False, True])
def test_oversized_yaml_or_alias_expansion_preserves_original(tmp_path, aliased):
    path = tmp_path / 'config.yaml'
    atomic_yaml(path, {'stable': True})
    original = path.read_bytes()
    shared = {'value': 'x' * 8192}
    value = {'items': [shared] * 300} if aliased else {'value': 'x' * (2 * 1024 * 1024)}
    with pytest.raises(ConfigError, match='超过'):
        atomic_yaml(path, value)
    assert path.read_bytes() == original
    assert list(tmp_path.iterdir()) == [path]


@pytest.mark.parametrize('number', ['1e400', 'NaN'])
def test_api_rejected_runtime_save_cannot_poison_existing_configuration(tmp_path, number):
    service = Application(Layout.resolve(tmp_path / 'control'))
    service.registry.save_runtimes({'runtimes': {}, 'providers': {}})
    path = service.layout.paths.config / 'runtimes.yaml'
    original = path.read_bytes()
    body = '{"runtimes":{"worker":{"kind":"external","argv":["/bin/false"],"config":{"budget":' + number + '}}},"providers":{}}'
    with TestClient(create_app(application=service), base_url='http://127.0.0.1') as client:
        token = client.get('/api/session').json()['csrf_token']
        response = client.put('/api/runtimes', content=body,
                              headers={'Origin': 'http://127.0.0.1', 'X-Mach-CSRF': token,
                                       'Content-Type': 'application/json'})
        assert response.status_code == 400, response.text
        assert path.read_bytes() == original
        recovered = client.get('/api/runtimes')
        assert recovered.status_code == 200
        assert recovered.json()['runtimes'] == {}


def test_configuration_writers_use_utf8_even_with_ascii_process_locale(tmp_path):
    script = '''
import locale
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from machinepilot.config import atomic_json, read_json
from machinepilot.core.registry import atomic_yaml, read_yaml
assert locale.getpreferredencoding(False).lower() in {'ascii', 'ansi_x3.4-1968'}
root = Path(sys.argv[2])
value = {'name': chr(0x914d) + chr(0x7f6e)}
atomic_json(root / 'config.json', value)
atomic_yaml(root / 'config.yaml', value)
assert read_json(root / 'config.json') == read_yaml(root / 'config.yaml') == value
'''
    result = subprocess.run(
        [sys.executable, '-I', '-X', 'utf8=0', '-c', script,
         str(Path(__file__).resolve().parents[1] / 'src'), str(tmp_path)],
        env={**os.environ, 'LC_ALL': 'C'}, capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr


def test_cli_rejects_overflow_without_replacing_existing_configuration(tmp_path):
    service = Application(Layout.resolve(tmp_path / 'control'))
    try:
        service.registry.save_runtimes({'runtimes': {}, 'providers': {}})
        path = service.layout.paths.config / 'runtimes.yaml'
        original = path.read_bytes()
    finally:
        service.close()
    source = tmp_path / 'replacement.json'
    source.write_text('{"runtimes":{"worker":{"kind":"external","argv":["/bin/false"],"config":{"budget":1e400}}},"providers":{}}')
    result = subprocess.run(
        [sys.executable, '-m', 'machinepilot', '--home', str(tmp_path / 'control'),
         'console', 'set-runtimes', '--file', str(source)],
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')},
        capture_output=True, text=True, timeout=20, check=False,
    )
    assert result.returncode == 1
    assert json.loads(result.stdout)['status'] == 'failed'
    assert 'Traceback' not in result.stderr
    assert path.read_bytes() == original
