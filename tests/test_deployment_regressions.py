import json
from pathlib import Path
import subprocess

import pytest

from praxismesh import deployment
from scripts import bootstrap


def test_offline_does_not_claim_ready(tmp_path, monkeypatch):
    monkeypatch.setattr(deployment, 'manager_available', lambda: False)
    result = deployment.report(tmp_path, probe=False)
    assert result['health']['status'] == 'unknown' and not result['ok']


def test_unrelated_host_unit_cannot_supply_instance_active_state(tmp_path, monkeypatch):
    monkeypatch.setattr(deployment, 'manager_available', lambda: True)
    monkeypatch.setattr(deployment, 'linger_state', lambda: 'unknown')
    monkeypatch.setattr(deployment, '_owner', lambda path: None)
    monkeypatch.setattr(deployment, 'unit_state', lambda unit: pytest.fail('不能将宿主同名 unit 的 active 当成本实例状态'))
    result = deployment.report(tmp_path, probe=False, running_version='test')
    assert result['service']['active'] == 'unknown' and result['service']['managed'] is None


def test_bootstrap_does_not_replace_registered_service_environment(tmp_path, monkeypatch, capsys):
    prefix = tmp_path / 'instance'
    with bootstrap.claim_prefix(prefix):
        (prefix / 'data').mkdir()
        (prefix / 'data/service.json').write_text('{}')
    monkeypatch.setattr(bootstrap, 'install', lambda *a, **kw: pytest.fail('不能覆盖仍登记服务的 venv'))
    assert bootstrap.main(['--prefix', str(prefix), '--no-serve']) == 2
    assert 'service uninstall' in json.loads(capsys.readouterr().out)['error']


def test_bootstrap_service_uses_installed_producer(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(bootstrap, 'choose_port', lambda port: 18899)
    def execute(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({'status':'installed', 'url':'http://127.0.0.1:18899'}), '')
    monkeypatch.setattr(bootstrap.subprocess, 'run', execute)
    result = bootstrap.install_service(tmp_path, 18899, enable_linger=True)
    assert result['status'] == 'installed' and '--enable-linger' in calls[0]
    assert 'service' in calls[0] and str(tmp_path / 'api-token') in calls[0]
