"""统一 CLI 保留旧 runs 字段和条数契约，不放宽 Web API 边界。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.core.state import State
from machinepilot.layout import Layout
from machinepilot.store import Store


def history(home, limit):
    result = subprocess.run(
        [sys.executable, '-m', 'machinepilot', '--home', str(home), 'history', '--limit', str(limit)],
        env={**os.environ, 'PYTHONPATH': str(Path(__file__).resolve().parents[1] / 'src')},
        capture_output=True, text=True, timeout=20, check=False,
    )
    return result


def test_native_and_platform_history_share_compatible_fields(tmp_path):
    home = tmp_path / 'control'
    with Store(home / 'state') as store:
        native = store.start_run('native-fixture', 'operate')
        store.finish_run(native, 'success', {'source': 'native-fixture'})
    with State(home / 'state') as state:
        platform = state.queue('platform-fixture', 'operate', {})
        state.finish_run(platform, 'success', {'source': 'platform-fixture'})
    result = history(home, 20)
    assert result.returncode == 0, result.stdout + result.stderr
    value = json.loads(result.stdout)
    assert value['runs'] == value['activity']
    assert {row['id'] for row in value['runs']} == {native, platform}
    limited = json.loads(history(home, 1).stdout)
    assert len(limited['runs']) == len(limited['activity']) == 1


def test_cli_retains_1000_limit_while_api_stays_limited_to_500(tmp_path):
    home = tmp_path / 'control'
    with Store(home / 'state') as store:
        store.db.executemany('INSERT INTO runs VALUES(?,?,?,?,?,?,?)', [
            (str(number), 'fixture', 'observe', float(number), float(number + 1), 'success', '{}')
            for number in range(501)
        ])
        store.db.commit()
    result = history(home, 1000)
    assert result.returncode == 0, result.stdout + result.stderr
    assert len(json.loads(result.stdout)['runs']) == 501
    with TestClient(create_app(Layout.resolve(home)), base_url='http://127.0.0.1') as client:
        assert client.get('/api/activity?limit=501').status_code == 422
        response = client.get('/api/activity?limit=500')
        assert response.status_code == 200
        assert len(response.json()['activity']) == 500


@pytest.mark.parametrize('limit', [-1, 0, 1001])
def test_cli_rejects_invalid_history_limits(tmp_path, limit):
    home = tmp_path / 'control'
    result = history(home, limit)
    assert result.returncode == 1
    assert 'Traceback' not in result.stderr
    assert '1到1000' in json.loads(result.stdout)['error']
    assert not home.exists()
