"""复用网关唯一候选配置 producer；不写 live，不接受任意代理路径。"""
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
        _failure(502, 'Super/Sub 模型池未就绪；请先在网关配置执行目标。')
    members = []
    for row in rows:
        if not isinstance(row, dict) or not all(_name(row.get(key)) for key in ('provider', 'model')):
            _failure(502, '网关兼容模型池格式不兼容；请检查网关版本。')
        # 历史 HTTP 池没有执行目标 ID，以带来源前缀的界面 ID 保留原有成员。
        target_id = f"legacy:{row['provider']}/{row['model']}"
        if not _name(target_id):
            _failure(502, '网关兼容模型池名称过长；请检查配置。')
        if not any(target['id'] == target_id for target in catalog):
            catalog.append({'id': target_id, 'provider': row['provider'], 'model': row['model'],
                            'agent': None, 'channel': 'gateway', 'capabilities': [], 'legacy': True})
        members.append(target_id)
    return members, 'provider_models'


def _project(data, url):
    candidate, running = data.get('candidate'), data.get('running')
    if not isinstance(candidate, dict) or not isinstance(running, dict):
        _failure(502, '网关候选配置不可读取；请在网关控制台修复配置后刷新。')
    revision = data.get('revision')
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        _failure(502, '网关未提供配置版本，暂不能安全保存；请更新网关后重试。')
    targets = candidate.get('execution_targets')
    if not isinstance(targets, list) or len(targets) > 200:
        _failure(502, '当前网关未提供统一执行目标目录；请更新网关后管理 Super/Sub。')
    catalog = []
    for target in targets:
        if not isinstance(target, dict) or not _name(target.get('id')) or not _name(target.get('model')):
            _failure(502, '网关执行目标目录格式不兼容；请检查网关版本。')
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
                _failure(502, 'Super/Sub 模型池未就绪；请先在网关配置执行目标。')
            snapshots.append(members)
        if any(member not in {target['id'] for target in catalog} for member in snapshots[1]):
            _failure(502, '候选池引用了不存在的执行目标；请先修复网关候选。')
        pools.append({'id': role, 'label': role.capitalize() if role == 'super' else 'Sub',
                      'running': snapshots[0], 'candidate': snapshots[1], 'target_format': target_format})
    return {'schema': SCHEMA, 'configured': True, 'available': True, 'url': url,
            'revision': revision, 'catalog': catalog, 'pools': pools,
            'pending_changes': any(pool['running'] != pool['candidate'] for pool in pools),
            'published': False}


def _translate(exc):
    if isinstance(exc, HTTPError):
        if exc.code == 409:
            _failure(409, '配置已被其他页面修改；请刷新模型池，再重新保存。')
        if exc.code in {400, 404, 422}:
            _failure(422, '网关拒绝了本次成员配置；请刷新可选目标后重试。')
        _failure(502, f'网关管理请求失败（HTTP {exc.code}）；未自动重试，请刷新确认候选状态。')
    if isinstance(exc, (URLError, TimeoutError, OSError)):
        _failure(503, '无法连接网关或请求超时；未自动重试，请刷新确认候选状态。')
    _failure(502, '网关管理响应格式不兼容或超过大小限制；请检查网关版本。')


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
        _failure(409, '尚未连接网关；请先连接再配置模型池。')
    if pool not in _POOLS:
        _failure(422, '只允许编辑 Super 或 Sub 模型池。')
    if (not isinstance(targets, list) or not 1 <= len(targets) <= 200
            or any(not _name(target) for target in targets) or len(set(targets)) != len(targets)):
        _failure(422, '模型池至少保留一个目标，成员不能重复。')
    if not isinstance(revision, str) or not _REVISION.fullmatch(revision):
        _failure(422, '配置版本无效；请刷新模型池后保存。')
    current = describe(base)
    if current['revision'] != revision:
        _failure(409, '配置已被其他页面修改；请刷新模型池，再重新保存。')
    if set(targets) - {target['id'] for target in current['catalog']}:
        _failure(422, '选择的执行目标不在网关目录中；请刷新后重新选择。')
    if pool == 'sub' and any(target['id'] in targets and 'native_session' in target['capabilities'] and 'native_task' not in target['capabilities']
                             for target in current['catalog']):
        _failure(422, '原生会话目标仅用于 Super，不能作为 Sub 无头执行目标。')
    selected = [next(item for item in current['catalog'] if item['id'] == target) for target in targets]
    target_format = next(item['target_format'] for item in current['pools'] if item['id'] == pool)
    if target_format == 'provider_models':
        if any(item['provider'] is None for item in selected):
            _failure(422, '当前兼容 HTTP 池只能添加 HTTP 目标；原生目标需使用网关统一执行池。')
        outgoing = [{'provider': item['provider'], 'model': item['model']} for item in selected]
        if len({(item['provider'], item['model']) for item in outgoing}) != len(outgoing):
            _failure(422, '兼容池不能重复添加同一个 Provider/Model。')
    else:
        if any(item.get('legacy') for item in selected):
            _failure(422, '此成员尚未登记为统一执行目标，请在网关登记后添加。')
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
            _failure(502, '网关没有确认候选保存；未自动重试，请刷新确认。')
        return _project(data, base) | {'saved': True, 'published': False,
                                     'notice': '模型池候选已保存，运行配置尚未改变。'}
    except GatewayManagementError:
        raise
    except (HTTPError, URLError, TimeoutError, OSError, ValueError, TypeError) as exc:
        _translate(exc)
