"""由本机操作员显式选择已安装的 Orchestra，不接管它的服务、配置或账本。"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

from ..gateway_view import _get, validate_gateway_url
from .manifest import PluginError


def _observe(binding):
    # 服务自己的 status 校验 service.json、unit 原文、systemd 与 /healthz。
    # 不用工作区 PATH 查找解释器，也不把插件包导入宿主进程。
    try:
        python, home = binding['python'], binding['home']
        if not Path(python).is_absolute() or not Path(home).is_absolute():
            raise ValueError
        raw = subprocess.check_output(
            [python, '-I', '-m', 'orchestra.service', 'status', '--home', home],
            cwd=home, stdin=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8,
        )
        if len(raw) > 65536:
            raise ValueError
        state = json.loads(raw)
        if not isinstance(state, dict) or state.get('home') != home or not state.get('unit'):
            raise ValueError
        url = validate_gateway_url(state['url'])
        if not url or not url.startswith('http://127.0.0.1:'):
            raise ValueError
        if 'unit' in binding and (binding['unit'], binding['url']) != (state['unit'], url):
            raise PluginError('deployment_conflict', '独立 Orchestra 的 unit 或地址已变化；请核实后重新绑定')
        if state.get('status') != 'ready' or state.get('running') is not True:
            raise PluginError('service_not_ready', '独立 Orchestra 未就绪；请用其自身的服务入口检查，不回退到旧服务')
        if not all(Path(state[key]).is_absolute() and Path(state[key]).is_file() for key in ('config', 'ledger')):
            raise ValueError
    except PluginError:
        raise
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError) as exc:
        raise PluginError('service_failed', '无法验证独立 Orchestra 的实例登记、服务或运行环境') from exc
    return state


def _public(state):
    return {key: state[key] for key in ('status', 'running', 'url', 'unit', 'home')} | {
        'owner': 'external', 'provider_status': 'not_verified',
    }


def status(binding):
    return _public(_observe(binding))


def bind(manager, *, instance=None, python=None):
    """仅 CLI 可写；解除绑定不启停服务，也不恢复过期 ready 记录。"""
    from ..plugin_targets import project
    from .deployment import REQUIRED_PERMISSIONS, _check_deployment, _deployment_lock

    with _deployment_lock(manager):
        plugin = manager.get('orchestra')
        deployment = _check_deployment(manager, plugin, require_config=False)
        if instance is None and python is None:
            if 'external_orchestra' not in deployment:
                raise PluginError('deployment_conflict', '未绑定独立 Orchestra')
            result = {'status': 'unbound', 'running': None}
            binding = None
        else:
            if not instance or not python:
                raise ValueError('绑定须同时指定 --instance 和 --python')
            if not (plugin['enabled'] and plugin['compatible'] and REQUIRED_PERMISSIONS <= set(plugin['granted_permissions'])):
                raise PluginError('permission_required', '请先启用兼容的 Orchestra 插件并确认执行权限')
            if not Path(python).is_absolute() or not os.access(python, os.X_OK):
                raise ValueError('--python 必须是可信的独立 Orchestra 环境的绝对可执行路径')
            binding = {'home': str(Path(instance).expanduser().absolute()), 'python': str(python)}
            state = _observe(binding)
            result = _public(state)
            binding.update(unit=state['unit'], url=state['url'])
            try:
                project(_get(state['url'], '/v1/execution-targets'))
            except (ValueError, OSError) as exc:
                raise PluginError('service_failed', '独立 Orchestra 运行目录不可用或不兼容；未更改绑定') from exc
        with manager._transaction() as conn:
            current = manager._public(conn, 'orchestra')
            if any(plugin[k] != current[k] for k in ('version', 'enabled', 'granted_permissions', 'source')):
                raise PluginError('deployment_conflict', '绑定期间插件状态已改变；未写入')
            if binding is None:
                del deployment['external_orchestra']
            else:
                deployment['external_orchestra'] = binding
            deployment['service_state'] = result
            conn.execute('UPDATE versions SET source_json=? WHERE id=? AND version=?',
                         (json.dumps(plugin['source']), 'orchestra', plugin['version']))
        return result


def managed_command(binding, request):
    """只用同一实例返回的配置和账本路径；不复制内容，不继承其他实例的默认值。"""
    state = _observe(binding)
    return [binding['python'], '-I', '-m', 'orchestra.cli', 'sub', '--config', state['config'],
            '--ledger', state['ledger'], '--gateway-url', state['url'], '--cwd', str(Path(request.cwd).resolve()),
            '--timeout', str(request.timeout)]
