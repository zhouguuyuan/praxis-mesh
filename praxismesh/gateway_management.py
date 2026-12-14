"""Reuse the gateway’s sole candidate-configuration producer; no live writes or arbitrary proxy paths."""
from __future__ import annotations

import json
import re
from urllib.error import HTTPError, URLError
from urllib.request import ProxyHandler, Request, build_opener

from .gateway_view import _LIMIT, _get, _NoRedirect, validate_gateway_url

SCHEMA = 'praxismesh.gateway-pools/1'
_POOLS = {'super': 'agentos-superior', 'sub': 'agentos-subordinate'}
_REVISION = re.compile(r'[0-9a-f]{64}\Z')


class GatewayManagementError(ValueError):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status = status
        self.detail = detail


def _failure(status, detail):
    raise GatewayManagementError(status, detail)


def _name(value):
    return isinstance(value, str) and 0 < len(value) <= 256 and not any(ord(c) < 32 or ord(c) == 127 for c in value)


def _members(source, canonical, catalog):
    mapping = source.get('model_pools')
    if isinstance(mapping, dict) and canonical in mapping:
        return mapping[canonical], 'target_ids'
    aliases = source.get('aliases')
    rows = aliases.get(canonical) if isinstance(aliases, dict) else None
    if not isinstance(rows, list) or not 1 <= len(rows) <= 200:
        _failure(502, 'Super/Sub model pools are not ready; configure gateway execution targets first.')
    members = []
    for row in rows:
        if not isinstance(row, dict) or not all(_name(row.get(key)) for key in ('provider', 'model')):
            _failure(502, 'Gateway compatibility-pool schema is incompatible; inspect the gateway version.')
        # Historical HTTP pools lack execution-target IDs; preserve members through source-prefixed UI IDs.
        target_id = f"legacy:{row['provider']}/{row['model']}"
        if not _name(target_id):
            _failure(502, 'Gateway compatibility-pool name is too long; inspect configuration.')
        if not any(target['id'] == target_id for target in catalog):
            catalog.append({'id': target_id, 'provider': row['provider'], 'model': row['model'],
                            'agent': None, 'channel': 'gateway', 'capabilities': [], 'legacy': True})
        members.append(target_id)
    return members, 'provider_models'


def _project(data, url):
    candidate, running = data.get('candidate'), data.get('running')
    if not isinstance(candidate, dict) or not isinstance(running, dict):
        _failure(502, 'Gateway candidate configuration is unreadable; repair it in the gateway console, then refresh.')
    revision = data.get('revision')
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        _failure(502, 'Gateway supplied no configuration revision; safe saving is unavailable until the gateway is updated.')
    targets = candidate.get('execution_targets')
    if not isinstance(targets, list) or len(targets) > 200:
        _failure(502, 'Gateway lacks the shared execution-target catalog; update before managing Super/Sub.')
    catalog = []
    for target in targets:
        if not isinstance(target, dict) or not _name(target.get('id')) or not _name(target.get('model')):
            _failure(502, 'Gateway execution-target catalog schema is incompatible; inspect the gateway version.')
        catalog.append({key: target.get(key) if _name(target.get(key)) else None
                        for key in ('id', 'model', 'provider', 'agent')}
                       | {'channel': target.get('channel') if target.get('channel') in {'gateway', 'seatmux', 'claude-official'} else None,
                          'capabilities': [value for value in ('native_session', 'native_task') if isinstance(target.get('capabilities'), list) and value in target['capabilities']]})
    pools = []
    for role, canonical in _POOLS.items():
        snapshots = []
        target_format = 'target_ids'
        for source in (running, candidate):
            members, target_format = _members(source, canonical, catalog)
            if (not isinstance(members, list) or not members or len(members) > 200
                    or any(not _name(item) for item in members) or len(set(members)) != len(members)):
                _failure(502, 'Super/Sub model pools are not ready; configure gateway execution targets first.')
            snapshots.append(members)
        if any(member not in {target['id'] for target in catalog} for member in snapshots[1]):
            _failure(502, 'Candidate pool references nonexistent execution targets; repair gateway candidates first.')
        pools.append({'id': role, 'label': role.capitalize() if role == 'super' else 'Sub',
                      'running': snapshots[0], 'candidate': snapshots[1], 'target_format': target_format})
    return {'schema': SCHEMA, 'configured': True, 'available': True, 'url': url,
            'revision': revision, 'catalog': catalog, 'pools': pools,
            'pending_changes': any(pool['running'] != pool['candidate'] for pool in pools),
            'published': False}


def _translate(exc):
    if isinstance(exc, HTTPError):
        if exc.code == 409:
            _failure(409, 'Configuration changed in another page; refresh model pools before saving again.')
        if exc.code in {400, 404, 422}:
            _failure(422, 'Gateway rejected this member configuration; refresh available targets before retrying.')
        _failure(502, f'Gateway management request failed (HTTP {exc.code}); no automatic retry. Refresh to confirm candidate state.')
    if isinstance(exc, (URLError, TimeoutError, OSError)):
        _failure(503, 'Cannot connect to gateway or request timed out; no automatic retry. Refresh to confirm candidate state.')
    _failure(502, 'Gateway management response is incompatible or oversized; inspect the gateway version.')


def describe(url: str | None) -> dict:
    base = validate_gateway_url(url)
    if base is None:
        return {'schema': SCHEMA, 'configured': False, 'available': False, 'url': None,
                'revision': None, 'catalog': [], 'pools': [], 'pending_changes': False, 'published': False}
    try:
        return _project(_get(base, '/admin/model-config'), base)
    except GatewayManagementError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        _translate(exc)


def replace_pool(url: str | None, *, pool: str, targets: list[str], revision: str) -> dict:
    base = validate_gateway_url(url)
    if base is None:
        _failure(409, 'Gateway is not connected; connect before configuring model pools.')
    if pool not in _POOLS:
        _failure(422, 'Only Super or Sub model pools may be edited.')
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 200
            or any(not _name(target) for target in targets) or len(set(targets)) != len(targets)):
        _failure(422, 'Model pools require at least one target without duplicate members.')
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        _failure(422, 'Invalid configuration revision; refresh model pools before saving.')
    current = describe(base)
    if current['revision'] != revision:
        _failure(409, 'Configuration changed in another page; refresh model pools before saving again.')
    if set(targets) - {target['id'] for target in current['catalog']}:
        _failure(422, 'Selected execution target is absent from the gateway catalog; refresh and reselect.')
    if pool == 'sub' and any(target['id'] in targets and 'native_session' in target['capabilities'] and 'native_task' not in target['capabilities']
                             for target in current['catalog']):
        _failure(422, 'Native-session targets support Super only, not Sub headless execution.')
    selected = [next(item for item in current['catalog'] if item['id'] == target) for target in targets]
    target_format = next(item['target_format'] for item in current['pools'] if item['id'] == pool)
    if target_format == 'provider_models':
        if any(item['provider'] is None for item in selected):
            _failure(422, 'Current compatibility HTTP pools accept HTTP targets only; native targets require shared gateway execution pools.')
        outgoing = [{'provider': item['provider'], 'model': item['model']} for item in selected]
        if len({(item['provider'], item['model']) for item in outgoing}) != len(outgoing):
            _failure(422, 'Compatibility pools cannot duplicate Provider/Model pairs.')
    else:
        if any(item.get('legacy') for item in selected):
            _failure(422, 'This member is not registered as a shared execution target; register it in the gateway first.')
        outgoing = targets
    body = json.dumps({'pool': _POOLS[pool], 'targets': outgoing, 'revision': revision}).encode()
    request = Request(base + '/admin/model-config/pools', data=body, method='PUT',
                      headers={'Content-Type': 'application/json', 'Accept': 'application/json',
                               'Origin': base, 'User-Agent': 'local-candidate-client'})
    try:
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        with opener.open(request, timeout=35) as response:
            raw = response.read(_LIMIT + 1)
        if len(raw) > _LIMIT:
            raise ValueError('oversized')
        data = json.loads(raw)
        if not isinstance(data, dict) or data.get('saved') is not True or data.get('published') is not False:
            _failure(502, 'Gateway did not confirm candidate save; no automatic retry. Refresh to confirm.')
        return _project(data, base) | {'saved': True, 'published': False,
                                     'notice': 'Model-pool candidates saved; runtime configuration is unchanged.'}
    except GatewayManagementError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        _translate(exc)
