"""复用 systemd/Compose 管理已登记服务，不创建第二个服务守护程序。"""
import re
import socket
import time
from urllib.parse import urlparse

import httpx

from machinepilot.config import ConfigError
from machinepilot.core.models import ActionPlan, ExecutionResult


def _target(resource,context):
    policy=resource.policy
    if policy.get('backend','systemd-user')=='systemd-user':
        unit=policy.get('unit') or ''
        if not re.fullmatch(r'[A-Za-z0-9_@.:-]+\.service',unit) or '..' in unit or unit.startswith('-'):
            raise ConfigError('需要明确登记的 user .service 名称，不接受通配符/系统 unit')
        return ['/usr/bin/systemctl','--user'],unit
    path=context.path(policy.get('compose_file',''),content=True)
    if not path.is_file():raise ConfigError('Compose 文件不存在')
    service=policy.get('service','')
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,99}',service):raise ConfigError('需要明确的 Compose service')
    return ['docker','compose','--file',str(path)],service


def _checks(policy,context):
    checks=[]
    if policy.get('health_url') or policy.get('tcp_port',0):
        context.need('network')
    if policy.get('health_url'):
        url=policy['health_url'];parsed=urlparse(url)
        if parsed.scheme not in {'http','https'} or not parsed.hostname or parsed.username or parsed.password:
            raise ConfigError('健康检查需要不含凭据的 HTTP(S) URL')
        try:
            from machinepilot.runtime_providers.providers import http_proxy
            with httpx.Client(timeout=5,follow_redirects=False,trust_env=False,proxy=http_proxy(url)) as client:
                with client.stream('GET',url) as response:
                    code=response.status_code  # 只需响应状态，不读取无界健康检查正文。
            checks.append({'type':'http','status':'healthy' if 200<=code<400 else 'unhealthy','code':code})
        except httpx.HTTPError as error:
            checks.append({'type':'http','status':'unhealthy','reason':type(error).__name__})
    if policy.get('tcp_port',0):
        try:
            with socket.create_connection((policy.get('tcp_host','127.0.0.1'),policy['tcp_port']),timeout=3):pass
            checks.append({'type':'tcp','status':'healthy'})
        except OSError:
            checks.append({'type':'tcp','status':'unhealthy','reason':'TCP 连接失败'})
    return checks


def discover(resource,context):
    command,target=_target(resource,context)
    if resource.policy.get('backend','systemd-user')=='systemd-user':
        result=context.command([*command,'show',target,'--property=LoadState,ActiveState,SubState,MainPID'],timeout=15)
        if result['returncode']:
            return {'status':'unknown','reason':'无法读取用户 systemd','target':target,'checks':[]}
        properties=dict(line.split('=',1) for line in result['stdout'].splitlines() if '=' in line)
        if properties.get('LoadState')!='loaded':
            return {'status':'unknown','reason':'已登记 unit 尚未加载，不自动创建/安装','target':target,'properties':properties,'checks':[]}
        active=properties.get('ActiveState')=='active'
    else:
        result=context.command([*command,'ps','--format','json',target],timeout=20)
        if result['returncode']:return {'status':'unknown','reason':'Compose 状态读取失败','checks':[]}
        import json
        text=result['stdout'].strip()
        try:
            rows=json.loads(text) if text.startswith('[') else [json.loads(line) for line in text.splitlines() if line]
        except ValueError:return {'status':'unknown','reason':'Compose 返回未知 JSON','checks':[]}
        active=bool(rows) and all(row.get('State')=='running' for row in rows)
        properties={'containers':rows}
    try:
        checks=_checks(resource.policy,context) if active else []
    except ConfigError as error:
        return {'status':'unknown','reason':str(error),'target':target,'active':active,'properties':properties,'checks':[]}
    healthy=active and all(check['status']=='healthy' for check in checks)
    return {'status':'healthy' if healthy else 'unhealthy','target':target,'active':active,'properties':properties,'checks':checks,'verification':'configured-checks' if checks else 'service-state-only'}


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    desired=resource.policy.get('desired_state','active')
    required=['service_restart']
    if snapshot['status']=='unknown':
        return ActionPlan(resource_id=resource.id,plugin=resource.plugin,configuration=resource.model_dump(mode='json'),snapshot=snapshot,status='blocked',warnings=[snapshot.get('reason','状态未知')])
    operation='stop' if desired=='stopped' else ('restart' if snapshot.get('active') else 'start')
    needed=(snapshot.get('active') if desired=='stopped' else snapshot['status']!='healthy')
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
                      actions=[{'type':'service','operation':operation}] if needed else [],required_permissions=required if needed else [],status='ready' if needed else 'unchanged')


def execute(resource,proposal,context):
    if not proposal.actions:return ExecutionResult(status='skipped',message='服务已满足登记期望状态',data=proposal.snapshot)
    context.need('service_restart')
    policy=resource.policy
    previous=context.state.get('recoveries',[])
    recent=[at for at in previous if at>time.time()-3600]
    if len(recent)>=policy.get('max_recoveries_per_hour',2):raise ConfigError('达到登记的每小时恢复次数；不继续重试')
    if recent and time.time()-max(recent)<policy.get('cooldown_seconds',300):raise ConfigError('恢复冷却期尚未结束')
    current=discover(resource,context)
    if current['status']=='unknown':raise ConfigError('当前状态未知，不能执行旧恢复计划')
    if current['properties']!=proposal.snapshot['properties']:raise ConfigError('服务身份/状态已变化，重新计划')
    command,target=_target(resource,context)
    # 在调用前记录恢复意图，未知结果也占用限额，不形成重复重启循环。
    context.state.set('recoveries',[*recent,time.time()])
    result=context.command([*command,proposal.actions[0]['operation'],target],timeout=60)
    if result['returncode']:
        return ExecutionResult(status='failed',message='服务操作失败，不自动重放',data={'returncode':result['returncode']})
    after=discover(resource,context)
    expected=(not after.get('active')) if policy.get('desired_state','active')=='stopped' else after['status']=='healthy'
    data={'before':current,'after':after,'operation':proposal.actions[0]['operation']}
    if resource.permissions.read_content and policy.get('backend','systemd-user')=='systemd-user':
        logs=context.command(['/usr/bin/journalctl','--user','-u',target,'-n',str(min(policy.get('log_lines',50),200)),'--no-pager'],timeout=15)
        data['logs']=logs['stdout'] if logs['returncode']==0 else None
    return ExecutionResult(status='success' if expected else 'partial',message='服务操作已执行并重新检查；实际健康状态见结果',data=data)
