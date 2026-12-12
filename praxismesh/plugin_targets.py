"""已部署 Orchestra 的有界只读目录；不读取配置、不导入插件、不验证模型。"""
from __future__ import annotations

import re
from urllib.error import HTTPError, URLError

from .gateway_view import _get, validate_gateway_url

SCHEMA = 'orchestra.execution-targets.v1'
_ID = re.compile(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}\Z')
_MODEL = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}\Z')
_REASONS = {
    'executor_unavailable': '此目标尚不支持无头任务执行，可用于原生 Super 会话。',
    'backend_plugin_disabled': '可选执行后端已停用，请在 Orchestra 中明确配置。',
    'cli_unavailable': '未发现所需的本机执行程序，请先安装并配置。',
}


class TargetCatalogError(ValueError):
    def __init__(self, status, detail):
        super().__init__(detail)
        self.status = status


def _invalid():
    raise TargetCatalogError(502, '插件执行目录不兼容或不完整；请更新插件并刷新，不自动选择目标。')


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
                        'reason': None if available else _REASONS.get(code, '本地执行前提尚未满足，请在 Orchestra 控制台检查。'),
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
        raise TargetCatalogError(404, '此插件未声明受支持的执行目标目录。')
    plugin = manager.get(plugin_id)
    if not plugin['enabled'] or not plugin['compatible'] or not REQUIRED_PERMISSIONS <= set(plugin['granted_permissions']):
        raise TargetCatalogError(403, '插件未启用、权限不足或版本不兼容；不会读取或执行插件代码。')
    deployment = plugin['source'].get('deployment')
    state = deployment.get('service_state', {}) if deployment else {}
    if state.get('status') != 'ready' or not state.get('url'):
        raise TargetCatalogError(409, '插件自有服务尚未就绪；请在扩展页启用服务并刷新状态。')
    try:
        url = validate_gateway_url(state['url'])
        return project(_get(url, '/v1/execution-targets'))
    except TargetCatalogError:
        raise
    except HTTPError as exc:
        if exc.code == 404:
            raise TargetCatalogError(409, '当前插件版本不支持执行目录；请在插件市场升级后重试。') from exc
        raise TargetCatalogError(503, '插件目录暂不可读取；未自动重试或选择其他服务。') from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise TargetCatalogError(503, '无法连接插件自有服务；请检查扩展页状态后重试。') from exc
    except (ValueError, TypeError, KeyError) as exc:
        raise TargetCatalogError(502, '插件目录地址或响应无效；未读取其他服务或本机配置。') from exc
