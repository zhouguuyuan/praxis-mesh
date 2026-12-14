"""Bounded read-only catalog for deployed Orchestra; never reads configuration, imports plugins or validates models."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import selectors
import subprocess
import time
from urllib.error import HTTPError, URLError

from .gateway_view import _get, validate_gateway_url

SCHEMA = 'orchestra.execution-targets.v1'
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z')
_REASONS = {
    'executor_unavailable': 'This target does not support headless tasks yet; it can serve native Super sessions.',
    'backend_plugin_disabled': 'Optional execution backend is disabled; explicitly configure it in Orchestra.',
    'cli_unavailable': 'Required local executable not found; install and configure it first.',
}


class TargetCatalogError(ValueError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def _invalid():
    raise TargetCatalogError(502, 'Plugin execution catalog is incompatible or incomplete; update the plugin and refresh, without automatic target selection.')


def project(data):
    if (data.get('schema') != SCHEMA or data.get('source') != 'running' or data.get('executed') is not False
            or data.get('availability_scope') != 'local_prerequisites_only'
            or not isinstance(data.get('targets'), list) or len(data['targets']) > 200):
        _invalid()
    targets = []
    seen = set()
    for row in data['targets']:
        if (not isinstance(row, dict) or not isinstance(row.get('id'), str) or not _ID.fullmatch(row['id'])
                or row['id'] in seen or not isinstance(row.get('model'), str) or not _MODEL.fullmatch(row['model'])
                or any(type(row.get(key)) is not bool for key in ('task_supported', 'available'))):
            _invalid()
        seen.add(row['id'])
        available = row['available'] and row['task_supported']
        code = row.get('reason_code')
        targets.append({'id': row['id'], 'model': row['model'],
                        'channel': row.get('channel') if row.get('channel') in {
                            'claude-official','codex-official','claude-native','codex-native',
                            'gateway','codex-gateway','seatmux'} else 'unknown',
                        'task_supported': row['task_supported'], 'available': available,
                        'reason': None if available else _REASONS.get(code, 'Local execution prerequisites are unmet; inspect the Orchestra console.'),
                        'authentication_verified': False, 'generation_verified': False,
                        'served_model': None, 'selected_account': None})
    pool = data.get('default_pool')
    if pool is not None:
        if (not isinstance(pool, dict) or pool.get('id') != 'agentos-subordinate' or pool.get('selection') is not None
                or not isinstance(pool.get('targets'), list) or len(pool['targets']) > 200
                or any(not isinstance(value, str) or value not in seen for value in pool['targets'])
                or len(set(pool['targets'])) != len(pool['targets']) or type(pool.get('available')) is not bool):
            _invalid()
        pool = {'id': pool['id'], 'selection': None, 'targets': pool['targets'],
                'available': pool['available'] and any(row['available'] and row['id'] in pool['targets'] for row in targets)}
    return {'schema': SCHEMA, 'source': 'running', 'executed': False,
            'availability_scope': 'local_prerequisites_only', 'targets': targets, 'default_pool': pool}


def describe(manager, plugin_id):
    from .plugins.deployment import REQUIRED_PERMISSIONS
    if plugin_id != 'orchestra':
        raise TargetCatalogError(404, 'This plugin declares no supported execution-target catalog.')
    plugin = manager.get(plugin_id)
    if not plugin['enabled'] or not plugin['compatible'] or not REQUIRED_PERMISSIONS <= set(plugin['granted_permissions']):
        raise TargetCatalogError(403, 'Plugin disabled, permissions insufficient or version incompatible; plugin code will not be read or executed.')
    deployment = plugin['source'].get('deployment')
    state = deployment.get('service_state', {}) if deployment else {}
    if state.get('status') != 'ready' or not state.get('url'):
        raise TargetCatalogError(409, 'Plugin-owned service is not ready; enable the service on the extensions page and refresh status.')
    try:
        url = validate_gateway_url(state['url'])
        return project(_get(url, '/v1/execution-targets'))
    except TargetCatalogError:
        raise
    except HTTPError as exc:
        if exc.code == 404:
            raise TargetCatalogError(409, 'Current plugin version lacks execution-catalog support; upgrade through the marketplace before retrying.') from exc
        raise TargetCatalogError(503, 'Plugin catalog is temporarily unreadable; no automatic retry or alternate service selection.') from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise TargetCatalogError(503, 'Cannot connect to plugin-owned service; inspect its extensions-page status before retrying.') from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise TargetCatalogError(502, 'Invalid plugin catalog address/response; no other service or local configuration was read.') from exc


NATIVE_TIMEOUT = 5
NATIVE_OUTPUT_LIMIT = 1024 * 1024


def _native_catalog(deployment):
    """Isolated entry performs declared capability discovery only, bounding time, both output streams and owned descendants."""
    from .runtime.process import ProcessRuntime
    native = deployment['runtime']['native']
    command = [deployment['python'], '-I', '-m', native['module'], *native['discovery_arguments']]
    buffers = {'stdout': bytearray(), 'stderr': bytearray()}
    deadline = time.monotonic() + NATIVE_TIMEOUT
    log = Path(deployment['home']) / 'native-catalog.log'
    # Private logs reject links; never echo plugin stderr or configuration paths to API callers.
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'wb') as stream:
        os.fchmod(stream.fileno(), 0o600)
        process = subprocess.Popen(command, cwd=deployment['home'], stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        try:
            with selectors.DefaultSelector() as selector:
                for label in buffers:
                    pipe = getattr(process, label)
                    os.set_blocking(pipe.fileno(), False)
                    selector.register(pipe, selectors.EVENT_READ, label)
                while selector.get_map():
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise TargetCatalogError(503, 'Native capability discovery timed out; no automatic retry; inspect private plugin logs.')
                    for key, _ in selector.select(min(remaining, 0.1)):
                        chunk = os.read(key.fileobj.fileno(), 64 * 1024)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        room = NATIVE_OUTPUT_LIMIT - sum(map(len, buffers.values()))
                        buffers[key.data].extend(chunk[:max(room, 0)])
                        if len(chunk) > room:
                            raise TargetCatalogError(502, 'Native capability catalog output exceeds budget; no other entry attempted.')
            try:
                code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise TargetCatalogError(503, 'Native capability discovery timed out; no automatic retry.') from exc
            if code:
                raise TargetCatalogError(503, 'Native capability discovery failed; inspect private plugin logs; no automatic login or model calls.')
        finally:
            ProcessRuntime._terminate_group(process)
            process.stdout.close()
            process.stderr.close()
            stream.write(f'exit={process.returncode}\n'.encode() + buffers['stdout'] + b'\nstderr:\n' + buffers['stderr'])
    try:
        return json.loads(buffers['stdout'])
    except (ValueError, UnicodeError) as exc:
        raise TargetCatalogError(502, 'Native capability discovery returned invalid JSON; inspect plugin version and private logs.') from exc


def project_native(data, channels):
    if (not isinstance(data, dict) or data.get('schema') != SCHEMA
            or data.get('source') != 'unconfigured' or data.get('executed') is not False
            or data.get('availability_scope') != 'local_prerequisites_only'
            or not isinstance(data.get('channels'), list) or len(data['channels']) > 200):
        _invalid()
    rows = {}
    for row in data['channels']:
        if not isinstance(row, dict) or not isinstance(row.get('id'), str):
            _invalid()
        if row['id'] not in channels:
            continue
        if (row['id'] in rows or type(row.get('native_task_supported')) is not bool
                or type(row.get('cli_available')) is not bool):
            _invalid()
        supported = row['native_task_supported']
        available = supported and row['cli_available']
        rows[row['id']] = {'id': row['id'], 'task_supported': supported, 'available': available,
                           'reason': None if available else _REASONS['cli_unavailable' if supported else 'executor_unavailable'],
                           'authentication_verified': False, 'generation_verified': False,
                           'served_model': None, 'selected_account': None}
    if set(rows) != set(channels):
        _invalid()
    return {'schema': SCHEMA, 'source': 'unconfigured', 'executed': False,
            'availability_scope': 'local_prerequisites_only', 'channels': [rows[name] for name in channels]}


def describe_native(manager, plugin_id):
    from .plugins.deployment import REQUIRED_PERMISSIONS, _check_deployment
    if plugin_id != 'orchestra':
        raise TargetCatalogError(404, 'This plugin declares no supported native capability catalog.')
    plugin = manager.get(plugin_id)
    if not plugin['enabled'] or not plugin['compatible'] or not REQUIRED_PERMISSIONS <= set(plugin['granted_permissions']):
        raise TargetCatalogError(403, 'Plugin disabled, permissions insufficient or version incompatible; capability discovery will not execute.')
    deployment = plugin['source'].get('deployment')
    if not deployment or not deployment['runtime'].get('native'):
        raise TargetCatalogError(409, 'Current plugin version declares no native tasks; explicitly upgrade through the marketplace.')
    try:
        _check_deployment(manager, plugin, require_config=False)
        return project_native(_native_catalog(deployment), deployment['runtime']['native']['channels'])
    except OSError as exc:
        raise TargetCatalogError(503, 'Cannot launch native capability discovery; inspect the deployed environment and private logs.') from exc
