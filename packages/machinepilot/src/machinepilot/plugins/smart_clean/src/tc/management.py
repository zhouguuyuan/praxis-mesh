"""同一登记真源的编辑、启停与受限 service 请求。"""
import copy
import time
from pathlib import Path

from . import config
from .engine import Blocked
from .runner import command, exclusive, perform, record, state


def persist(data, old):
    config.save(data, config.CONFIG)
    if (config.HOME / '.config/systemd/user/mach-clean-deploy.service').is_file():
        result = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-deploy.service'])
        if result['returncode']:
            config.save(old, config.CONFIG)
            rollback = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-deploy.service'])
            raise RuntimeError('部署刷新失败，登记已回退；沙箱恢复 rc=' + str(rollback['returncode']) + ': ' + result['output'])


def change(policy_id, *, enabled=None, replacement=None):
    with exclusive():
        old = config.load(config.CONFIG)
        data = copy.deepcopy(old)
        matches = [p for p in data['policies'] if p['id'] == policy_id]
        if not matches:
            raise ValueError('不存在的策略')
        p = matches[0]
        if replacement is not None:
            if (replacement.get('id') != policy_id or replacement.get('root') != p.get('root')
                    or replacement.get('kind') != p['kind'] or replacement.get('action') != p.get('action')):
                raise ValueError('编辑不可更换 id、根、adapter 或固定动作；请重新接入')
            if p['kind'] == 'legacy_gc' and replacement.get('retention_days') != p.get('retention_days'):
                raise ValueError('领域保留期由原项目正式命令定义；不能只改登记值，请由原owner更新unit后重新迁入')
            p.clear()
            p.update(replacement, enabled=False)
        if enabled is not None:
            if enabled:
                preview = perform(p, False)
                if preview['status'] != 'success':
                    raise Blocked('启用前预览未通过：' + str(preview))
            p['enabled'] = enabled
        config.validate(data)
        persist(data, old)
        s = state()
        s['enabled_since'][policy_id] = time.time()
        config.atomic_json(config.STATE / 'results.json', s)
        return {'id': policy_id, 'enabled': p['enabled'], 'status': 'success'}


def enqueue(ids, apply=False):
    """页面只写请求并启动受限 service，不在 Web 进程获得删除权限。"""
    import uuid

    with exclusive():
        data = config.load(config.CONFIG)
        policies = [p for p in data['policies'] if p['id'] in ids]
        if not ids or set(ids) != {p['id'] for p in policies}:
            raise ValueError('请选择有效策略')
        if apply and any(not p['enabled'] for p in policies):
            raise ValueError('执行前必须启用策略')
        path = config.STATE / 'request.json'
        if path.exists():
            raise Blocked('已有手动请求待执行；检查 cleanup service 状态')
        request = {'id': str(uuid.uuid4()), 'ids': ids, 'apply': apply, 'at': time.time()}
        config.atomic_json(path, request)
    r = command(['/usr/bin/systemctl', '--user', 'start', '--wait', 'mach-clean-cleanup.service'], timeout=1850)
    result_path = config.STATE / 'request-result.json'
    if result_path.exists():
        result = config.parse(result_path.read_text())
        if result.get('id') == request['id']:
            return result
    raise RuntimeError('受限执行器未返回本次结果：' + r['output'])


def consume_request():
    path = config.STATE / 'request.json'
    if not path.exists():
        return None
    request = config.parse(path.read_text())
    if set(request) != {'id', 'ids', 'apply', 'at'} or type(request['apply']) is not bool or not isinstance(request['ids'], list):
        raise ValueError('手动请求格式错误')
    data = config.load(config.CONFIG)
    policies = [p for p in data['policies'] if p['id'] in request['ids']]
    if set(request['ids']) != {p['id'] for p in policies} or not policies:
        raise ValueError('请求策略不存在')
    if request['apply'] and any(not p['enabled'] for p in policies):
        raise Blocked('请求策略已停用')
    if time.time() - request['at'] > 600:
        result = {'id': request['id'], 'status': 'failed', 'error': '手动请求已过10分钟，未执行；请重新预览'}
    else:
        results = [perform(p, request['apply']) for p in policies]
        from .runner import retire
        for p, r in zip(policies, results):
            record(r)
            retire(p, r)
        result = {'id': request['id'], 'status': 'success' if all(r['status'] == 'success' for r in results) else 'degraded', 'results': results}
    config.atomic_json(config.STATE / 'request-result.json', result)
    path.unlink()
    return result
