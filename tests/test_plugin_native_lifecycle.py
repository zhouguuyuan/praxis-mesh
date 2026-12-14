"""Native-only upgrade/rollback missing-configuration compatibility; no model calls or global configuration changes."""
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from praxismesh.plugins import deployment
from praxismesh.plugins.manifest import PluginError
from praxismesh.plugins.sources import OWNER_MARKER
from praxismesh.runtime import RuntimeRequest, runtime_for
from praxismesh.server import create_app
from test_plugin_deployment import candidate, PERMISSIONS  # noqa: F401
from test_plugin_upgrade import NEW_REVISION, perform, services, upgrade_candidate  # noqa: F401

NATIVE = {
    'module': 'fixture',
    'arguments': ['task', '--channel', '{channel}', '--cwd', '{cwd}', '--timeout', '{timeout}'],
    'discovery_arguments': ['targets'],
    'channels': ['claude-native', 'claude-official'],
}

NATIVE_TOML = (
    '\n[runtime.native]\n'
    'module="fixture"\n'
    'arguments=["task","--channel","{channel}","--cwd","{cwd}","--timeout","{timeout}"]\n'
    'discovery_arguments=["targets"]\n'
    'channels=["claude-native","claude-official"]\n'
)


def _prepare_candidate(state):
    manager, registry, runner, _, _ = state
    deployment._deploy(
        manager, registry, 'fixture', granted_permissions=PERMISSIONS,
        runner=runner, start_service=False, prepare_only=True,
    )


def _add_native(manager, versions=('0.1.0', '0.2.0')):
    for version in versions:
        path = manager._slot('fixture', version) / deployment.DEPLOYMENT_FILE
        path.write_text(path.read_text() + NATIVE_TOML)
        with manager._transaction() as conn:
            source = json.loads(conn.execute(
                'SELECT source_json FROM versions WHERE id=? AND version=?',
                ('fixture', version),
            ).fetchone()[0])
            source['deployment']['runtime']['native'] = dict(NATIVE)
            conn.execute(
                'UPDATE versions SET source_json=? WHERE id=? AND version=?',
                (json.dumps(source), 'fixture', version),
            )


def test_native_upgrade_and_activate_without_service_allows_missing_config(upgrade_candidate, monkeypatch):
    manager, _, _, calls, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)
    old_home = Path(manager.get('fixture')['source']['deployment']['home'])
    private_data = old_home / 'private.dat'
    private_data.write_text('keep-old-data')
    config.unlink()

    result = perform(upgrade_candidate)
    assert result['plugin']['version'] == '0.2.0'
    assert result['service'] is None
    assert result['deployment']['config'] == str(config)
    assert not config.exists()
    assert (old_home / 'venv/bin/python').is_file()
    assert private_data.read_text() == 'keep-old-data'

    before_calls = len(calls)
    monkeypatch.setattr('praxismesh.plugins.manager.fetch_github', lambda *a, **kw: pytest.fail('Rollback must not download'))
    back = deployment.activate(manager, 'fixture', '0.1.0', granted_permissions=PERMISSIONS)
    assert back['plugin']['version'] == '0.1.0'
    assert back['deployment']['previous_version'] == '0.2.0'
    assert back['deployment']['config'] == str(config)
    assert back['service'] is None
    assert not config.exists()
    assert len(calls) == before_calls


def test_native_upgrade_and_activate_with_stopped_service_allows_missing_config(upgrade_candidate, monkeypatch):
    manager, _, _, _, config = upgrade_candidate
    calls, running, _ = services(upgrade_candidate, monkeypatch)
    _add_native(manager)
    running['0.1.0'] = False
    config.unlink()

    result = perform(upgrade_candidate)
    assert result['plugin']['version'] == '0.2.0'
    assert result['service']['status'] == 'off'
    assert result['deployment']['config'] == str(config)
    assert not config.exists()
    assert not any(action == 'on' for _, action in calls)

    back = deployment.activate(manager, 'fixture', '0.1.0', granted_permissions=PERMISSIONS)
    assert back['plugin']['version'] == '0.1.0'
    assert back['service']['status'] == 'off'
    assert back['deployment']['config'] == str(config)
    assert not config.exists()
    assert not any(action == 'on' for _, action in calls)


def test_native_missing_config_rejected_when_service_active(upgrade_candidate, monkeypatch):
    manager, _, _, _, config = upgrade_candidate
    calls, running, _ = services(upgrade_candidate, monkeypatch)
    _add_native(manager)
    running['0.1.0'] = True
    config.unlink()

    with pytest.raises(PluginError):
        perform(upgrade_candidate)
    assert manager.get('fixture')['version'] == '0.1.0'
    assert running['0.1.0'] is True
    assert not any(action == 'off' for _, action in calls)

    with pytest.raises(PluginError):
        deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=PERMISSIONS)
    assert manager.get('fixture')['version'] == '0.1.0'
    assert running['0.1.0'] is True
    assert not any(action == 'off' for _, action in calls)


@pytest.mark.parametrize('native_versions', [('0.1.0',), ('0.2.0',)])
def test_native_missing_config_rejected_when_either_version_non_native(upgrade_candidate, monkeypatch, native_versions):
    manager, _, _, _, config = upgrade_candidate
    calls, running, _ = services(upgrade_candidate, monkeypatch)
    _add_native(manager, native_versions)
    running['0.1.0'] = False
    config.unlink()

    with pytest.raises(PluginError):
        deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=PERMISSIONS)
    assert manager.get('fixture')['version'] == '0.1.0'
    assert not any(action == 'off' for _, action in calls)


def test_native_activate_allows_missing_candidate_config_when_old_config_present(upgrade_candidate):
    manager, _, _, _, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)
    candidate_config = manager.root / 'deployments/fixture/0.2.0/providers.yaml'
    candidate_config.unlink()

    result = deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=PERMISSIONS)
    assert result['plugin']['version'] == '0.2.0'
    assert result['deployment']['config'] == str(config)
    assert config.read_text() == 'private-user-config\n'
    assert not candidate_config.exists()


@pytest.mark.parametrize('kind', ['broken_symlink', 'symlink', 'directory', 'outside_bounds', 'parent_escape'])
def test_native_missing_config_still_rejects_unsafe_config_paths(upgrade_candidate, tmp_path, kind):
    manager, _, _, _, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)

    config.unlink()
    if kind == 'broken_symlink':
        config.symlink_to(tmp_path / 'missing.yaml')
    elif kind == 'symlink':
        real = tmp_path / 'real.yaml'
        real.write_text('external')
        config.symlink_to(real)
    elif kind == 'directory':
        config.mkdir()
    else:
        with manager._transaction() as conn:
            source = json.loads(conn.execute(
                'SELECT source_json FROM versions WHERE id=? AND version=?',
                ('fixture', '0.1.0'),
            ).fetchone()[0])
            source['deployment']['config'] = str(config.parent / '../../../outside.yaml' if kind == 'parent_escape'
                                                  else tmp_path / 'outside.yaml')
            conn.execute(
                'UPDATE versions SET source_json=? WHERE id=? AND version=?',
                (json.dumps(source), 'fixture', '0.1.0'),
            )

    with pytest.raises(PluginError) as error:
        deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=PERMISSIONS)
    assert error.value.code == 'unsafe_state'
    assert manager.get('fixture')['version'] == '0.1.0'


@pytest.mark.parametrize('tamper', ['owner_marker', 'descriptor_mismatch'])
def test_native_missing_config_still_rejects_unknown_ownership_or_descriptor(upgrade_candidate, tamper):
    manager, _, _, _, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)
    config.unlink()

    if tamper == 'owner_marker':
        marker = manager.root / 'deployments/fixture/0.2.0' / OWNER_MARKER
        marker.write_text(json.dumps({'revision': 'c' * 40, 'plugin_id': 'fixture'}))
    else:
        descriptor_path = manager._slot('fixture', '0.2.0') / deployment.DEPLOYMENT_FILE
        descriptor_path.write_text(descriptor_path.read_text().replace('claude-official', 'claude-other'))

    with pytest.raises(PluginError) as error:
        deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=PERMISSIONS)
    assert error.value.code == 'unsafe_state'
    assert manager.get('fixture')['version'] == '0.1.0'


def test_native_rollback_preserves_missing_config_and_synthetic_runtime_works(upgrade_candidate, monkeypatch, tmp_path):
    manager, _, _, _, config = upgrade_candidate
    _, running, control = services(upgrade_candidate, monkeypatch)
    _add_native(manager)
    running['0.1.0'] = False
    config.unlink()

    def fail_new_status(mgr, plugin_id, action, **kw):
        version = kw.get('selected_version') or mgr.get(plugin_id)['version']
        if version == '0.2.0' and action == 'status':
            raise PluginError('service_failed', 'synthetic-status-error')
        return control(mgr, plugin_id, action, **kw)

    monkeypatch.setattr(deployment, '_control_service', fail_new_status)
    with pytest.raises(PluginError) as error:
        perform(upgrade_candidate)
    assert error.value.code == 'switch_failed'

    current = manager.get('fixture')
    assert current['version'] == '0.1.0'
    assert current['enabled'] is True
    assert current['source']['deployment']['config'] == str(config)
    assert not config.exists()

    project = tmp_path / 'project'
    project.mkdir()
    with runtime_for('fixture', manager.root.parent, execution_mode='native', channel='claude-native') as adapter:
        request = RuntimeRequest('native_after_rollback', 'synthetic-prompt', project, timeout=5)
        adapter.start(request)
        events = list(adapter.events(request.run_id))
        assert adapter.wait(request.run_id).process_exit_code == 0
    assert any(event.kind == 'agent.message' and event.payload == {'text': 'fixture'} for event in events)
    assert json.loads((project / 'argv.json').read_text()) == [
        '-I', '-m', 'fixture', 'task', '--channel', 'claude-native', '--cwd', str(project.resolve()), '--timeout', '5',
    ]


def test_native_missing_config_keeps_permission_and_concurrency_guards(upgrade_candidate, monkeypatch):
    manager, registry, runner, _, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)
    config.unlink()

    with pytest.raises(PluginError) as denied:
        deployment.activate(manager, 'fixture', '0.2.0', granted_permissions=[])
    assert denied.value.code == 'permission_required'
    assert manager.get('fixture')['version'] == '0.1.0'
    assert not config.exists()

    prepare = deployment._deploy
    def disabling(*args, **options):
        prepared = prepare(*args, **options)
        manager.disable('fixture')
        return prepared

    monkeypatch.setattr(deployment, '_deploy', disabling)
    with pytest.raises(PluginError) as conflict:
        deployment.upgrade(
            manager, registry, 'fixture', granted_permissions=PERMISSIONS,
            version='0.2.0', revision=NEW_REVISION, runner=disabling,
        )
    assert conflict.value.code == 'deployment_conflict'
    assert manager.get('fixture')['version'] == '0.1.0'
    assert manager.get('fixture')['enabled'] is False
    assert not config.exists()


def test_http_native_upgrade_and_activate_with_missing_config(upgrade_candidate, monkeypatch):
    manager, registry, runner, _, config = upgrade_candidate
    _prepare_candidate(upgrade_candidate)
    _add_native(manager)
    config.unlink()

    monkeypatch.setattr(deployment, 'marketplace', lambda: registry)
    monkeypatch.setattr(deployment, '_run', runner)
    with TestClient(
        create_app(manager.root.parent, token='synthetic-token'),
        base_url='http://127.0.0.1:8766',
        headers={'Authorization': 'Bearer synthetic-token'},
    ) as client:
        upgraded = client.post('/api/plugins/fixture/upgrade', json={
            'granted_permissions': PERMISSIONS, 'version': '0.2.0', 'revision': NEW_REVISION,
        })
        assert upgraded.status_code == 200, upgraded.text
        assert upgraded.json()['plugin']['version'] == '0.2.0'
        assert upgraded.json()['deployment']['config'] == str(config)
        assert not config.exists()

        back = client.post('/api/plugins/fixture/activate', json={
            'version': '0.1.0', 'granted_permissions': PERMISSIONS,
        })
        assert back.status_code == 200, back.text
        assert back.json()['plugin']['version'] == '0.1.0'
        assert back.json()['deployment']['config'] == str(config)
        assert not config.exists()
