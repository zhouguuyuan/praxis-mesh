"""已部署 Orchestra 的有界只读目录；不读取配置、不导入插件、不验证模型。"""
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
        memberships = row.get('pool_memberships', [])
        capabilities = row.get('capabilities', [])
        if any(not isinstance(values, list) or len(values) > 200 or
               any(not isinstance(v, str) or not _ID.fullmatch(v) for v in values)
               for values in (memberships, capabilities)):
            _invalid()
        targets.append({'id': row['id'], 'model': row['model'],
                        'super_member': 'agentos-superior' in memberships,
                        'capabilities': capabilities,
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
    if deployment and 'external_orchestra' in deployment:
        from .plugins.external_orchestra import status
        from .plugins.manifest import PluginError
        try:
            state = status(deployment['external_orchestra'])
        except PluginError as exc:
            raise TargetCatalogError(503, str(exc)) from exc
    else:
        state = deployment.get('service_state', {}) if deployment else {}
    if state.get('status') != 'ready' or not state.get('url'):
        raise TargetCatalogError(409, '插件自有服务尚未就绪；请在扩展页启用服务并刷新状态。')
    try:
        url = validate_gateway_url(state['url'])
        if not url:
            raise ValueError('未指定目录地址')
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


def validate_orchestra_sub(manager, target_id):
    """校验 Sub 只能来自运行目录声明的 default_pool；不按 alias 或角色猜模型。"""
    if not isinstance(target_id, str) or not target_id.strip():
        raise ValueError('Orchestra Sub target ID 必须是非空字符串')
    catalog = describe(manager, 'orchestra')
    pool = catalog.get('default_pool') or {}
    members = pool.get('targets', [])
    rows = {row['id']: row for row in catalog.get('targets', [])}
    if target_id not in members or target_id not in rows:
        raise ValueError('指定 Sub 不在 Orchestra 运行中的 default_pool')
    return target_id


def validate_orchestra_super(manager, target_id):
    """校验顶层 Orchestra Agent 必须是运行目录标记的 Super member。"""
    if not isinstance(target_id, str) or not target_id.strip():
        raise PermissionError('Orchestra Super 必须显式使用运行目录中的 target ID')
    catalog = describe(manager, 'orchestra')
    row = {item['id']: item for item in catalog.get('targets', [])}.get(target_id)
    if row is None or row.get('super_member') is not True:
        raise PermissionError('指定 Orchestra Agent 不是运行目录登记的 Super member')
    return target_id


def orchestra_bindings(manager, *, budget, sub=None, super_target=None, execution_id=None, token=None):
    """只绑定宿主点名的池成员。Orchestra sub --model 消费目标 ID，而非模型名。"""
    from .orchestration import ModelProfile, RuntimeBinding
    if sub is None and super_target is None:
        raise ValueError('须指定 Orchestra 的 Sub 或 Super 目标 ID')
    catalog = describe(manager, 'orchestra')
    members = (catalog['default_pool'] or {}).get('targets', [])
    rows = {row['id']: row for row in catalog['targets']}
    bindings, profiles = {}, []
    for tier in ('sub', 'super'):
        target_id = sub if tier == 'sub' else super_target
        if target_id is None:
            continue
        row = rows.get(target_id)
        if not row or not (target_id in members if tier == 'sub' else row['super_member']):
            raise ValueError(f'指定目标不在 Orchestra 运行中的 {tier} 池；请用 orchestra targets 查看')
        # 同一目标可以是两个池的成员。通过本机前提不等于认证或服务可用。
        profile_id = f'{tier}:{target_id}'
        profiles.append(ModelProfile(profile_id, tier, capabilities=row['capabilities'] or None,
                                     availability='unknown' if row['available'] else 'unavailable'))
        bindings[tier] = RuntimeBinding('orchestra', model=target_id, profile_id=profile_id,
                                        options={'execution_mode': 'managed', 'execution_id': execution_id,
                                                 'token': token, 'process_budget': budget})
    return bindings, profiles


NATIVE_TIMEOUT = 5
NATIVE_OUTPUT_LIMIT = 1024 * 1024


def _native_catalog(deployment):
    """隔离入口只做声明的能力发现；同时限制时间、两条输出流和自有后代。"""
    from .runtime.process import ProcessRuntime
    native = deployment['runtime']['native']
    command = [deployment['python'], '-I', '-m', native['module'], *native['discovery_arguments']]
    buffers = {'stdout': bytearray(), 'stderr': bytearray()}
    deadline = time.monotonic() + NATIVE_TIMEOUT
    log = Path(deployment['home']) / 'native-catalog.log'
    # 私有日志拒绝链接，不把插件 stderr 或配置路径回显给 API 调用方。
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
                        raise TargetCatalogError(503, '原生能力发现超时；未自动重试，请检查插件私有日志。')
                    for key, _ in selector.select(min(remaining, 0.1)):
                        chunk = os.read(key.fileobj.fileno(), 64 * 1024)
                        if not chunk:
                            selector.unregister(key.fileobj)
                            continue
                        room = NATIVE_OUTPUT_LIMIT - sum(map(len, buffers.values()))
                        buffers[key.data].extend(chunk[:max(room, 0)])
                        if len(chunk) > room:
                            raise TargetCatalogError(502, '原生能力目录输出超过预算；未尝试其他入口。')
            try:
                code = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            except subprocess.TimeoutExpired as exc:
                raise TargetCatalogError(503, '原生能力发现超时；未自动重试。') from exc
            if code:
                raise TargetCatalogError(503, '原生能力发现失败；请检查插件私有日志，不自动登录或调用模型。')
        finally:
            ProcessRuntime._terminate_group(process)
            process.stdout.close()
            process.stderr.close()
            stream.write(f'exit={process.returncode}\n'.encode() + buffers['stdout'] + b'\nstderr:\n' + buffers['stderr'])
    try:
        return json.loads(buffers['stdout'])
    except (ValueError, UnicodeError) as exc:
        raise TargetCatalogError(502, '原生能力发现未返回有效 JSON；请检查插件版本和私有日志。') from exc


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
        raise TargetCatalogError(404, '此插件未声明受支持的原生能力目录。')
    plugin = manager.get(plugin_id)
    if not plugin['enabled'] or not plugin['compatible'] or not REQUIRED_PERMISSIONS <= set(plugin['granted_permissions']):
        raise TargetCatalogError(403, '插件未启用、权限不足或版本不兼容；不会执行能力发现。')
    deployment = plugin['source'].get('deployment')
    if not deployment or not deployment['runtime'].get('native'):
        raise TargetCatalogError(409, '当前插件版本未声明原生任务；请在插件市场明确升级。')
    try:
        _check_deployment(manager, plugin, require_config=False)
        return project_native(_native_catalog(deployment), deployment['runtime']['native']['channels'])
    except OSError as exc:
        raise TargetCatalogError(503, '原生能力发现无法启动；请检查已部署环境和私有日志。') from exc
