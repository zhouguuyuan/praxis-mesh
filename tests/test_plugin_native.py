"""Synthetic process acceptance for native plugin integration; no login, model calls or host-account reads."""
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
import tarfile
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from praxismesh import plugin_targets
from praxismesh.plugins import Registry
from praxismesh.plugins import deployment
from praxismesh.plugins.manifest import PluginError
from praxismesh.runtime import RuntimeRequest, runtime_for
from praxismesh.sdk import Platform
from praxismesh.server import create_app
from test_plugin_deployment import candidate, PERMISSIONS, REVISION

NATIVE = {'module': 'fixture', 'arguments': ['task', '--channel', '{channel}', '--cwd', '{cwd}', '--timeout', '{timeout}'],
          'discovery_arguments': ['targets'], 'channels': ['claude-native', 'claude-official']}
CATALOG = {'schema': plugin_targets.SCHEMA, 'source': 'unconfigured', 'executed': False,
           'availability_scope': 'local_prerequisites_only', 'targets': [], 'channels': [
               {'id': 'claude-native', 'cli_available': True, 'native_task_supported': True},
               {'id': 'claude-official', 'cli_available': False, 'native_task_supported': True},
               {'id': 'other-native', 'cli_available': True, 'native_task_supported': True}]}


@pytest.fixture
def native(candidate, monkeypatch):
    manager, _, runner, calls, package = candidate
    manifest = package / 'praxismesh-plugin.toml'
    manifest.write_text(manifest.read_text().replace('id="fixture"', 'id="orchestra"'))
    descriptor = package / deployment.DEPLOYMENT_FILE
    descriptor.write_text(descriptor.read_text().replace('name="fixture"', 'name="orchestra"')
                          .replace('"{timeout}"]', '"{timeout}","--gateway-url","{gateway_url}"]') + '''
[runtime.native]
module="fixture"
arguments=["task","--channel","{channel}","--cwd","{cwd}","--timeout","{timeout}"]
discovery_arguments=["targets"]
channels=["claude-native","claude-official"]
[service]
module="fixture.service"
''')
    archive = io.BytesIO()
    with tarfile.open(fileobj=archive, mode='w:gz') as stream:
        for path in package.iterdir():
            stream.add(path, arcname='root/' + path.name)
    monkeypatch.setattr('praxismesh.plugins.manager.fetch_github', lambda *a, **kw: archive.getvalue())
    registry = Registry({'schema': 'agentos.plugin-index/1', 'plugins': [
        {'id': 'orchestra', 'repository': 'example/fixture', 'revision': REVISION, 'version': '0.1.0', 'description': 'Synthetic'}]})
    result = deployment.deploy(manager, registry, 'orchestra', granted_permissions=PERMISSIONS,
                               runner=runner, start_service=False)
    assert len(calls) == 3 and result['service'] is None
    assert result['deployment']['service_state']['status'] == 'not_started'
    return manager, result, registry


def executable(native, script):
    path = Path(native[1]['deployment']['python'])
    path.write_text('#!' + sys.executable + '\n' + script)
    path.chmod(0o700)


def task_script(receipt=None, pause=False):
    receipt = receipt or {'status': 'success', 'native_exit_code': 0, 'response': 'synthetic-only',
                          'served_model': None, 'selected_account': None, 'task_completion_verified': False}
    return ('import sys,json,pathlib,time\n'
            'pathlib.Path("argv.json").write_text(json.dumps(sys.argv[1:]))\n'
            'pathlib.Path("prompt.txt").write_text(sys.stdin.read())\n'
            + ('time.sleep(60)\n' if pause else '') + f'print(json.dumps({receipt!r}))\n')


@pytest.mark.parametrize('explicit', [False, True])
def test_api_native_without_config_or_service_keeps_native_model_default(native, tmp_path, explicit):
    manager, result, _ = native
    Path(result['deployment']['config']).unlink()
    executable(native, task_script())
    project = tmp_path / 'project'; project.mkdir()
    (project / '.praxismesh.toml').write_text('model="old-managed-target"\ntimeout=37\n')
    with TestClient(create_app(manager.root.parent, token='synthetic'), base_url='http://127.0.0.1:8766',
                    headers={'Authorization': 'Bearer synthetic'}) as client:
        workspace = client.post('/api/workspaces', json={'path': str(project)}).json()
        task = client.post('/api/tasks', json={'workspace_id': workspace['id'], 'goal': 'synthetic task',
                                              'acceptance': ['Caller inspects actual deliverable']}).json()
        body = {'runtime': 'orchestra', 'execution_mode': 'native', 'channel': 'claude-native'}
        if explicit:
            body.update(model='native-model', timeout=23)
        response = client.post(f"/api/tasks/{task['id']}/runs", json=body)
        assert response.status_code == 200, response.text
        run = response.json()
        assert run['result']['execution'] == {'mode': 'native', 'channel': 'claude-native',
                                               'requested_model': 'native-model' if explicit else None}
        assert run['result']['receipt']['served_model'] is None
        saved = client.get(f"/api/tasks/{task['id']}/runs").json()['runs'][0]
        assert saved['result']['execution'] == run['result']['execution']
        assert client.get('/api/tasks', params={'workspace_id': workspace['id']}).json()['tasks'][0]['status'] != 'succeeded'
    argv = json.loads((project / 'argv.json').read_text())
    assert argv == ['-I', '-m', 'fixture', 'task', '--channel', 'claude-native', '--cwd', str(project),
                    '--timeout', '23.0' if explicit else '37'] + (['--model', 'native-model'] if explicit else [])
    assert 'synthetic task' in (project / 'prompt.txt').read_text()
    assert 'old-managed-target' not in argv


@pytest.mark.parametrize('options', [
    {'execution_mode': 'native'}, {'execution_mode': 'native', 'channel': 'codex-native'},
    {'execution_mode': 'native', 'channel': 'claude-native', 'config': 'ignored'},
    {'execution_mode': 'native', 'channel': 'claude-native', 'gateway_url': 'http://127.0.0.1:1'},
    {'execution_mode': 'invalid'}, {'channel': 'claude-native'}])
def test_invalid_selection_never_starts(native, options):
    with pytest.raises((ValueError, PluginError)):
        runtime_for('orchestra', native[0].root.parent, **options)


def test_managed_without_owned_service_never_falls_back_to_production_gateway(native, tmp_path):
    project = tmp_path / 'project'; project.mkdir()
    request = RuntimeRequest('no_implicit_gateway', 'Synthetic', project)
    with runtime_for('orchestra', native[0].root.parent) as adapter:
        with pytest.raises(PluginError, match='other gateways are never connected automatically'):
            adapter.command(request)
    with runtime_for('orchestra', native[0].root.parent, gateway_url='http://127.0.0.1:9') as adapter:
        assert adapter.command(request)[-2:] == ['--gateway-url', 'http://127.0.0.1:9']
    assert not (project / 'argv.json').exists()


def test_native_discovery_uses_isolated_cli_even_without_configuration(native, monkeypatch):
    manager, result, _ = native
    Path(result['deployment']['config']).unlink()
    executable(native, 'import json,sys,pathlib\n'
               'assert sys.argv[1:]==["-I","-m","fixture","targets"]\n'
               'assert sys.stdin.read()==""\n'
               f'print(json.dumps({CATALOG!r}))\n')
    monkeypatch.setattr(plugin_targets, '_get', lambda *a: pytest.fail('Native discovery must not use HTTP'))
    value = plugin_targets.describe_native(manager, 'orchestra')
    assert [row['id'] for row in value['channels']] == NATIVE['channels']
    assert value['channels'][0]['available'] is True
    assert value['channels'][1]['available'] is False
    assert value['channels'][0]['authentication_verified'] is False
    assert (Path(result['deployment']['home']) / 'native-catalog.log').stat().st_mode & 0o777 == 0o600
    with TestClient(create_app(manager.root.parent, token='synthetic'), base_url='http://127.0.0.1:8766',
                    headers={'Authorization': 'Bearer synthetic'}) as client:
        assert client.get('/api/plugins/orchestra/native-channels').json() == value
    manager.disable('orchestra')
    with pytest.raises(plugin_targets.TargetCatalogError) as denied:
        plugin_targets.describe_native(manager, 'orchestra')
    assert denied.value.status == 403


@pytest.mark.parametrize('failure', ['json', 'output', 'stderr', 'timeout', 'exit'])
def test_discovery_failures_are_bounded_not_retried(native, monkeypatch, failure):
    scripts = {'json': 'print("invalid")', 'output': 'print("x"*4096)',
               'stderr': 'import sys;sys.stderr.write("x"*4096)',
               'timeout': 'import time;time.sleep(60)', 'exit': 'raise SystemExit(2)'}
    executable(native, scripts[failure])
    monkeypatch.setattr(plugin_targets, 'NATIVE_OUTPUT_LIMIT', 512)
    monkeypatch.setattr(plugin_targets, 'NATIVE_TIMEOUT', 0.2)
    with pytest.raises(plugin_targets.TargetCatalogError):
        plugin_targets.describe_native(native[0], 'orchestra')
    log = Path(native[1]['deployment']['home']) / 'native-catalog.log'
    assert log.stat().st_size < 600


@pytest.mark.parametrize('bad', ['source', 'executed', 'missing', 'duplicate', 'boolean'])
def test_native_projection_rejects_bad_contract_and_does_not_promote_auth(bad):
    data = deepcopy(CATALOG)
    if bad == 'source': data['source'] = 'running'
    elif bad == 'executed': data['executed'] = True
    elif bad == 'missing': data['channels'].pop(0)
    elif bad == 'duplicate': data['channels'].append(data['channels'][0])
    else: data['channels'][0]['native_task_supported'] = 'true'
    with pytest.raises(plugin_targets.TargetCatalogError):
        plugin_targets.project_native(data, NATIVE['channels'])


@pytest.mark.parametrize('ending', ['denied', 'timeout', 'cancelled'])
def test_run_preserves_mode_on_denial_timeout_and_cancel_no_replay(native, tmp_path, ending):
    executable(native, task_script({'error': {'code': 'permission_required'}, 'status': 'error'}
                                  if ending == 'denied' else None, pause=ending != 'denied'))
    project = tmp_path / 'project'; project.mkdir()
    with Platform(native[0].root.parent) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, 'Synthetic task', acceptance=['Manual inspection'])
        run = platform.run(task.id, 'orchestra', execution_mode='native', channel='claude-native', timeout=1,
                           on_started=(lambda run_id: platform.cancel(run_id)) if ending == 'cancelled' else None)
        assert run.status == {'denied': 'blocked', 'timeout': 'failed', 'cancelled': 'cancelled'}[ending]
        assert run.result['execution'] == {'mode': 'native', 'channel': 'claude-native', 'requested_model': None}
        assert len(platform.tasks.runs(task.id)) == 1


def test_concurrent_projects_keep_distinct_cwd_model_and_stdin(native, tmp_path):
    executable(native, task_script())
    def execute(index):
        project = tmp_path / str(index); project.mkdir()
        with runtime_for('orchestra', native[0].root.parent, execution_mode='native', channel='claude-native') as adapter:
            request = RuntimeRequest('native_' + str(index), 'prompt-' + str(index), project,
                                     model='model-' + str(index), timeout=5)
            adapter.start(request)
            list(adapter.events(request.run_id))
            assert adapter.wait(request.run_id).process_exit_code == 0
        assert (project / 'prompt.txt').read_text() == 'prompt-' + str(index)
        assert json.loads((project / 'argv.json').read_text())[-1] == 'model-' + str(index)
    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(execute, range(2)))


@pytest.mark.parametrize('value', [0.5, 3601])
def test_native_timeout_does_not_silently_widen(native, tmp_path, value):
    project = tmp_path / 'project'; project.mkdir()
    with runtime_for('orchestra', native[0].root.parent, execution_mode='native', channel='claude-native') as adapter:
        with pytest.raises(ValueError, match='1–3600'):
            adapter.start(RuntimeRequest('invalid_timeout', 'prompt', project, timeout=value))
    assert not (project / 'argv.json').exists()


@pytest.mark.parametrize('old,new', [
    ('channels=["claude-native","claude-official"]', 'channels=[]'),
    ('channels=["claude-native","claude-official"]', 'channels=["claude-native","claude-native"]'),
    ('discovery_arguments=["targets"]', 'discovery_arguments=["{config}"]'),
    ('discovery_arguments=["targets"]', 'discovery_arguments=[]'),
    ('"--channel","{channel}"', '"--channel","prefix{channel}"'),
    ('"--channel","{channel}"', '"--channel","{channel}","{channel}"'),
    ('"--channel","{channel}"', '"--channel","{config}"'),
    ('[runtime.native]\nmodule="fixture"', '[runtime.native]\nmodule="bad;module"'),
])
def test_native_descriptor_rejects_unsupported_argv_and_channels(native, old, new):
    path = native[0]._slot('orchestra', '0.1.0') / deployment.DEPLOYMENT_FILE
    text = path.read_text()
    assert text.count(old) == 1
    path.write_text(text.replace(old, new))
    with pytest.raises(PluginError):
        deployment.descriptor(path)


def test_api_and_cli_install_only_preserve_explicit_choice(native, monkeypatch):
    from praxismesh.cli import parser
    manager, _, registry = native
    monkeypatch.setattr(deployment, 'marketplace', lambda: registry)
    monkeypatch.setattr(deployment, '_control_service', lambda *a, **kw: pytest.fail('Installation alone must not start services'))
    with TestClient(create_app(manager.root.parent, token='synthetic'), base_url='http://127.0.0.1:8766',
                    headers={'Authorization': 'Bearer synthetic'}) as client:
        response = client.post('/api/plugins/orchestra/deploy', json={'granted_permissions': PERMISSIONS,
                                                                     'start_service': False})
        assert response.status_code == 201, response.text
        assert response.json()['service'] is None
        for invalid in ('false', 0):
            assert client.post('/api/plugins/orchestra/deploy', json={'granted_permissions': PERMISSIONS,
                                                                       'start_service': invalid}).status_code == 422
    args = parser().parse_args(['plugin', 'deploy-index', 'orchestra', '--index', 'index.json', '--no-service'])
    assert args.no_service is True
    args = parser().parse_args(['run', 'task_synthetic', '--runtime', 'orchestra', '--execution-mode', 'native',
                                '--channel', 'claude-native'])
    assert args.execution_mode == 'native' and args.channel == 'claude-native' and args.model is None
