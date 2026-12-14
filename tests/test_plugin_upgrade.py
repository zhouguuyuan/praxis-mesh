"""Prepare-before-switch, failure recovery and configuration/permission retention; synthetic services call no models."""
import io
import json
from pathlib import Path
import tarfile

import pytest
from fastapi.testclient import TestClient

from test_plugin_deployment import candidate, PERMISSIONS  # noqa: F401
from praxismesh.plugins import Registry, deployment
from praxismesh.plugins.manifest import PluginError
from praxismesh.server import create_app

NEW_REVISION = 'b' * 40


@pytest.fixture
def upgrade_candidate(candidate, monkeypatch):
    manager, original, runner, calls, package = candidate
    result = deployment.deploy(manager, original, 'fixture', granted_permissions=PERMISSIONS, runner=runner)
    config = Path(result['deployment']['config'])
    config.write_text('private-user-config\n')
    for path in package.iterdir():
        path.write_text(path.read_text().replace('0.1.0', '0.2.0'))
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode='w:gz') as archive:
        for path in package.iterdir():
            archive.add(path, arcname='root/' + path.name)
    monkeypatch.setattr('praxismesh.plugins.manager.fetch_github', lambda *a, **kw: data.getvalue())
    registry = Registry({'schema': 'agentos.plugin-index/1', 'plugins': [{
        'id': 'fixture', 'repository': 'example/fixture', 'version': '0.2.0',
        'revision': NEW_REVISION, 'description': 'Explicit upgrade candidate'}]})
    return manager, registry, runner, calls, config


def perform(state, **kwargs):
    manager, registry, runner, _, _ = state
    return deployment.upgrade(manager, registry, 'fixture', granted_permissions=PERMISSIONS,
                              version='0.2.0', revision=NEW_REVISION, runner=runner, **kwargs)


def services(state, monkeypatch):
    manager, registry, runner, _, _ = state
    # Prepare the new environment for upgrade reuse; add synthetic service contracts to both descriptors.
    deployment._deploy(manager, registry, 'fixture', granted_permissions=PERMISSIONS,
                       runner=runner, start_service=False, prepare_only=True)
    for version in ('0.1.0', '0.2.0'):
        path = manager._slot('fixture', version) / deployment.DEPLOYMENT_FILE
        path.write_text(path.read_text() + '\n[service]\nmodule="fixture.service"\n')
        with manager._transaction() as conn:
            source = json.loads(conn.execute('SELECT source_json FROM versions WHERE id=? AND version=?',
                                            ('fixture', version)).fetchone()[0])
            source['deployment']['service'] = {'module': 'fixture.service'}
            conn.execute('UPDATE versions SET source_json=? WHERE id=? AND version=?',
                         (json.dumps(source), 'fixture', version))
    calls = []
    running = {'0.1.0': True, '0.2.0': False}
    def control(manager, plugin_id, action, *, selected_version=None):
        version = selected_version or manager.get(plugin_id)['version']
        calls.append((version, action))
        if action == 'on':
            running[version] = True
        elif action == 'off':
            running[version] = False
        return {'status': 'ready' if running[version] else 'off', 'running': running[version]}
    monkeypatch.setattr(deployment, '_control_service', control)
    return calls, running, control


def test_upgrade_stages_without_changing_current_and_preserves_config(upgrade_candidate):
    manager, registry, runner, calls, config = upgrade_candidate
    def checked(command, **options):
        assert manager.get('fixture')['version'] == '0.1.0'
        assert manager.get('fixture')['enabled'] is True
        runner(command, **options)
    result = deployment.upgrade(manager, registry, 'fixture', granted_permissions=PERMISSIONS,
                                version='0.2.0', revision=NEW_REVISION, runner=checked)
    assert result['plugin']['version'] == '0.2.0'
    assert result['deployment']['previous_version'] == '0.1.0'
    assert result['deployment']['config'] == str(config)
    assert config.read_text() == 'private-user-config\n'
    assert len(calls) == 6
    old_python = manager.root / 'deployments/fixture/0.1.0/venv/bin/python'
    assert old_python.is_file()
    back = deployment.activate(manager, 'fixture', '0.1.0', granted_permissions=PERMISSIONS)
    assert back['plugin']['version'] == '0.1.0'
    assert back['deployment']['previous_version'] == '0.2.0'
    assert len(calls) == 6  # Rollback neither downloads nor reinstalls.
    assert config.read_text() == 'private-user-config\n'


@pytest.mark.parametrize('version,revision,grants', [
    ('0.2.0', 'c'*40, PERMISSIONS), ('0.3.0', NEW_REVISION, PERMISSIONS),
    ('0.2.0', NEW_REVISION, []),
])
def test_explicit_target_and_grants_checked_before_install(upgrade_candidate, version, revision, grants):
    manager, registry, runner, calls, _ = upgrade_candidate
    with pytest.raises(PluginError):
        deployment.upgrade(manager, registry, 'fixture', granted_permissions=grants,
                           version=version, revision=revision, runner=runner)
    assert len(calls) == 3
    assert manager.get('fixture')['version'] == '0.1.0'


def test_install_failure_does_not_stop_old_service(upgrade_candidate, monkeypatch):
    manager = upgrade_candidate[0]
    control_calls = []
    monkeypatch.setattr(deployment, '_control_service', lambda *a, **kw: control_calls.append(a))
    def fail(*args, **kwargs):
        kwargs['log'].write_text('synthetic-install-error')
        raise PluginError('deployment_failed', 'synthetic-install-error')
    with pytest.raises(PluginError, match='synthetic-install-error'):
        deployment.upgrade(manager, upgrade_candidate[1], 'fixture', granted_permissions=PERMISSIONS,
                           version='0.2.0', revision=NEW_REVISION, runner=fail)
    assert control_calls == []
    assert manager.get('fixture')['version'] == '0.1.0'
    assert manager.get('fixture')['enabled'] is True


def test_service_upgrade_and_explicit_switch_back(upgrade_candidate, monkeypatch):
    calls, running, _ = services(upgrade_candidate, monkeypatch)
    result = perform(upgrade_candidate)
    assert result['service']['status'] == 'ready'
    assert calls == [('0.1.0','status'), ('0.1.0','off'), ('0.2.0','on')]
    assert running == {'0.1.0': False, '0.2.0': True}
    deployment.activate(upgrade_candidate[0], 'fixture', '0.1.0', granted_permissions=PERMISSIONS)
    assert running == {'0.1.0': True, '0.2.0': False}


def test_stopped_service_stays_stopped(upgrade_candidate, monkeypatch):
    calls, running, _ = services(upgrade_candidate, monkeypatch)
    running['0.1.0'] = False
    result = perform(upgrade_candidate)
    assert result['service']['status'] == 'off'
    assert not any(action == 'on' for _, action in calls)


def test_disabled_plugin_not_silently_enabled(upgrade_candidate, monkeypatch):
    services(upgrade_candidate, monkeypatch)
    upgrade_candidate[0].disable('fixture')
    result = perform(upgrade_candidate)
    assert result['plugin']['enabled'] is False
    assert result['service']['status'] == 'off'


def test_new_service_failure_restores_previous_selection_and_service(upgrade_candidate, monkeypatch):
    calls, running, control = services(upgrade_candidate, monkeypatch)
    def fail(manager, plugin_id, action, **kw):
        if manager.get(plugin_id)['version'] == '0.2.0' and action == 'on':
            raise PluginError('service_failed', 'synthetic-start-error')
        return control(manager, plugin_id, action, **kw)
    monkeypatch.setattr(deployment, '_control_service', fail)
    with pytest.raises(PluginError) as error:
        perform(upgrade_candidate)
    assert error.value.code == 'switch_failed'
    assert upgrade_candidate[0].get('fixture')['version'] == '0.1.0'
    assert running == {'0.1.0': True, '0.2.0': False}
    assert ('0.2.0','off') in calls


def test_cleanup_failure_does_not_claim_rollback_or_restart_old(upgrade_candidate, monkeypatch):
    calls, running, control = services(upgrade_candidate, monkeypatch)
    def fail(manager, plugin_id, action, **kw):
        version = kw.get('selected_version') or manager.get(plugin_id)['version']
        if version == '0.2.0' and action in {'on','off'}:
            raise PluginError('service_failed', 'synthetic-unknown-service')
        return control(manager, plugin_id, action, **kw)
    monkeypatch.setattr(deployment, '_control_service', fail)
    with pytest.raises(PluginError) as error:
        perform(upgrade_candidate)
    assert error.value.code == 'rollback_failed'
    assert upgrade_candidate[0].get('fixture')['enabled'] is False
    assert running['0.1.0'] is False
    assert ('0.1.0','on') not in calls


def test_restore_failure_is_not_reported_as_success(upgrade_candidate, monkeypatch):
    services(upgrade_candidate, monkeypatch)
    def fail(manager, plugin_id, action, **kw):
        if action == 'on':
            raise PluginError('service_failed', 'synthetic-start-error')
        return {'status':'off', 'running':False} if action == 'off' else {'status':'ready','running':True}
    monkeypatch.setattr(deployment, '_control_service', fail)
    with pytest.raises(PluginError) as error:
        perform(upgrade_candidate)
    assert error.value.code == 'rollback_failed'
    assert upgrade_candidate[0].get('fixture')['version'] == '0.1.0'


def test_select_version_cannot_bypass_service_lifecycle(upgrade_candidate):
    perform(upgrade_candidate)
    with pytest.raises(PluginError, match='activate-version'):
        upgrade_candidate[0].select_version('fixture', '0.1.0')


def test_concurrent_disable_during_install_is_not_overwritten(upgrade_candidate):
    manager, registry, runner, _, _ = upgrade_candidate
    def disabling(command, **options):
        runner(command, **options)
        manager.disable('fixture')
    with pytest.raises(PluginError, match='state changed'):
        deployment.upgrade(manager, registry, 'fixture', granted_permissions=PERMISSIONS,
                           version='0.2.0', revision=NEW_REVISION, runner=disabling)
    assert manager.get('fixture')['version'] == '0.1.0'
    assert manager.get('fixture')['enabled'] is False


def test_missing_config_rejected_before_install(upgrade_candidate):
    manager, _, _, calls, config = upgrade_candidate
    config.unlink()
    with pytest.raises(PluginError, match='private plugin configuration'):
        perform(upgrade_candidate)
    assert len(calls) == 3
    assert manager.get('fixture')['version'] == '0.1.0'


def test_same_version_different_source_not_overwritten(upgrade_candidate):
    manager, registry, _, _, _ = upgrade_candidate
    perform(upgrade_candidate)
    other = registry.entries()[0] | {'revision': 'c'*40}
    index = Registry({'schema':'agentos.plugin-index/1','plugins':[other]})
    with pytest.raises(PluginError):
        deployment.upgrade(manager,index,'fixture',version='0.2.0',revision='c'*40,granted_permissions=PERMISSIONS)
    assert manager.get('fixture')['source']['revision'] == NEW_REVISION


def test_api_consumes_upgrade_and_activate(upgrade_candidate, monkeypatch):
    manager, registry, runner, _, _ = upgrade_candidate
    monkeypatch.setattr(deployment, 'marketplace', lambda: registry)
    monkeypatch.setattr(deployment, '_run', runner)
    with TestClient(create_app(manager.root.parent, token='synthetic-token'),
                    base_url='http://127.0.0.1:8766', headers={'Authorization':'Bearer synthetic-token'}) as client:
        denied = client.post('/api/plugins/fixture/upgrade', json={
            'granted_permissions':[], 'version':'0.2.0','revision':NEW_REVISION})
        assert denied.status_code >= 400
        upgraded = client.post('/api/plugins/fixture/upgrade', json={
            'granted_permissions':PERMISSIONS, 'version':'0.2.0','revision':NEW_REVISION})
        assert upgraded.status_code == 200, upgraded.text
        assert upgraded.json()['plugin']['version'] == '0.2.0'
        back = client.post('/api/plugins/fixture/activate', json={'version':'0.1.0','granted_permissions':PERMISSIONS})
        assert back.status_code == 200, back.text
        assert back.json()['plugin']['version'] == '0.1.0'


def test_deployment_operations_share_the_same_lock(upgrade_candidate):
    manager = upgrade_candidate[0]
    with deployment._deployment_lock(manager):
        for action in ('on', 'off', 'status'):
            with pytest.raises(PluginError) as error:
                deployment.control_service(manager, 'fixture', action)
            assert error.value.code == 'deployment_busy'
        with pytest.raises(PluginError) as error:
            perform(upgrade_candidate)
        assert error.value.code == 'deployment_busy'


def test_activate_requires_new_explicit_grants(upgrade_candidate):
    perform(upgrade_candidate)
    with pytest.raises(PluginError, match='explicitly granting'):
        deployment.activate(upgrade_candidate[0], 'fixture', '0.1.0', granted_permissions=[])
    assert upgrade_candidate[0].get('fixture')['version'] == '0.2.0'


def test_unknown_old_stop_is_not_reported_as_switched(upgrade_candidate, monkeypatch):
    calls, _, control = services(upgrade_candidate, monkeypatch)
    def unknown(manager, plugin_id, action, **kw):
        if action == 'off':
            raise PluginError('service_failed', 'old-stop-unknown')
        return control(manager, plugin_id, action, **kw)
    monkeypatch.setattr(deployment, '_control_service', unknown)
    with pytest.raises(PluginError, match='old-stop-unknown'):
        perform(upgrade_candidate)
    assert upgrade_candidate[0].get('fixture')['version'] == '0.1.0'
    assert not any(action == 'on' for _, action in calls)


def test_cli_explicit_upgrade_target():
    from praxismesh.cli import parser
    args = parser().parse_args(['plugin','upgrade-index','fixture','--index','index.json',
                               '--version','0.2.0','--revision',NEW_REVISION])
    assert args.version == '0.2.0' and args.revision == NEW_REVISION
    back = parser().parse_args(['plugin','activate-version','fixture','0.1.0'])
    assert back.version == '0.1.0' and back.grant == []
