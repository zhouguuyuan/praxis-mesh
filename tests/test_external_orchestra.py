"""独立实例显式绑定；不访问真实账号、服务或用户目录。"""
import json
import sys

import pytest

from praxismesh import plugin_targets
from praxismesh.plugins import PluginManager, deployment, external_orchestra
from praxismesh.plugins.manifest import PluginError
from praxismesh.runtime.process import RuntimeRequest


@pytest.fixture
def instance(tmp_path, monkeypatch):
    package = tmp_path / 'package'
    package.mkdir()
    (package / 'praxismesh-plugin.toml').write_text('''schema_version=1
id="orchestra"
name="Orchestra"
version="0.1.5"
description="合成部署"
requires_praxismesh=">=2.0.0a1,<3"
permissions=["network","process.execute","workspace.read","workspace.write"]
profiles=[]
[[extensions]]
id="runtime"
point="runtime"
kind="declarative"
handler="capability.call"
[extensions.config]
capability="fixture.runtime"
''')
    manager = PluginManager(tmp_path / 'platform')
    manager.install_directory(package)
    manager.enable('orchestra', granted_permissions=sorted(deployment.REQUIRED_PERMISSIONS))
    with manager._transaction() as conn:
        source = {'deployment': {'python': 'unused', 'home': 'unused', 'config': 'unused',
                                 'service': {'module': 'unused'}, 'runtime': {'arguments': ['{gateway_url}']},
                                 'service_state': {'status': 'ready', 'url': 'http://127.0.0.1:11111'}}}
        conn.execute('UPDATE versions SET source_json=? WHERE id=?', (json.dumps(source), 'orchestra'))
    monkeypatch.setattr(deployment, '_check_deployment', lambda m, p, **kw: p['source']['deployment'])
    home = tmp_path / 'external'
    home.mkdir()
    for name in ('config', 'ledger'):
        (home / name).touch()
    state = {'home': str(home), 'unit': 'orchestra-demo.service', 'status': 'ready', 'running': True,
             'url': 'http://127.0.0.1:22222', 'config': str(home / 'config'), 'ledger': str(home / 'ledger')}
    def observe(command, **kwargs):
        assert command == [sys.executable, '-I', '-m', 'orchestra.service', 'status', '--home', str(home)]
        return json.dumps(state).encode()

    def catalog(url, path):
        assert (url, path) == (state['url'], '/v1/execution-targets')
        return {'schema': plugin_targets.SCHEMA, 'source': 'running', 'executed': False,
                'availability_scope': 'local_prerequisites_only', 'targets': []}

    monkeypatch.setattr(external_orchestra.subprocess, 'check_output', observe)
    monkeypatch.setattr(external_orchestra, '_get', catalog)
    monkeypatch.setattr(plugin_targets, '_get', catalog)
    return manager, state, {'instance': home, 'python': sys.executable}


def test_explicit_binding_status_catalog_command_and_rollback(instance, tmp_path):
    manager, state, options = instance
    result = external_orchestra.bind(manager, **options)
    assert result['owner'] == 'external' and 'config' not in result and 'ledger' not in result
    assert deployment.control_service(manager, 'orchestra', 'status') == result
    assert plugin_targets.describe(manager, 'orchestra')['source'] == 'running'
    for action in ('on', 'off'):
        with pytest.raises(PluginError, match='不能启停'):
            deployment.control_service(manager, 'orchestra', action)
    with pytest.raises(ValueError, match='混用'):
        deployment.runtime_for('orchestra', manager.root.parent, gateway_url='http://127.0.0.1:11111')
    runtime = deployment.runtime_for('orchestra', manager.root.parent)
    request = RuntimeRequest('probe', 'probe', tmp_path, model='slot')
    command = runtime.command(request)
    assert command[:5] == [sys.executable, '-I', '-m', 'orchestra.cli', 'sub']
    for flag, value in [('--gateway-url', state['url']), ('--config', state['config']),
                        ('--ledger', state['ledger']), ('--model', 'slot')]:
        assert command[command.index(flag) + 1] == value
    assert external_orchestra.bind(manager)['status'] == 'unbound'
    with pytest.raises(PluginError, match='绑定已改变'):
        runtime.command(request)
    with pytest.raises(plugin_targets.TargetCatalogError) as error:
        plugin_targets.describe(manager, 'orchestra')
    assert error.value.status == 409


@pytest.mark.parametrize('change', [{'unit': 'other.service'}, {'url': 'http://127.0.0.1:33333'},
                                    {'status': 'off', 'running': False}, {'url': 'https://example.org'}])
def test_instance_drift_or_offline_never_falls_back(instance, tmp_path, change):
    manager, state, options = instance
    external_orchestra.bind(manager, **options)
    runtime = deployment.runtime_for('orchestra', manager.root.parent)
    state.update(change)
    with pytest.raises(plugin_targets.TargetCatalogError) as error:
        plugin_targets.describe(manager, 'orchestra')
    assert error.value.status == 503
    with pytest.raises(PluginError):
        runtime.command(RuntimeRequest('probe', 'probe', tmp_path))


def test_invalid_catalog_or_revoked_grants_cannot_bind(instance, monkeypatch):
    manager, _, options = instance
    before = manager.get('orchestra')['source']
    monkeypatch.setattr(external_orchestra, '_get', lambda *_: {})
    with pytest.raises(PluginError, match='目录'):
        external_orchestra.bind(manager, **options)
    manager.disable('orchestra')
    with pytest.raises(PluginError, match='权限'):
        external_orchestra.bind(manager, **options)
    assert manager.get('orchestra')['source'] == before
