"""systemd 的宿主窄接口；PID 隔离 worker 不得到 D-Bus 或任意命令权限。"""
import re

from .rpc import endpoint, call

from machinepilot.config import ConfigError
from machinepilot.process import run_process


def allowed(resource, argv, write):
    unit = resource.policy.get('unit') or ''
    if not re.fullmatch(r'[A-Za-z0-9_@.:-]+\.service', unit) or '..' in unit or unit.startswith('-'):
        return False
    readonly = ['/usr/bin/systemctl', '--user', 'show', unit, '--property=LoadState,ActiveState,SubState,MainPID']
    if argv == readonly:
        return True
    if write and resource.permissions.service_restart and argv in [['/usr/bin/systemctl', '--user', action, unit] for action in ('start', 'stop', 'restart')]:
        return True
    log_lines = min(resource.policy.get('log_lines', 50), 200)
    return resource.permissions.read_content and argv == ['/usr/bin/journalctl', '--user', '-u', unit, '-n', str(log_lines), '--no-pager']


def broker(resource, *, write=False, cancel_event=None):
    def dispatch(value):
        argv=value.get('argv')
        if set(value)!={'argv'} or not isinstance(argv,list) or not allowed(resource,argv,write):
            raise ConfigError('服务 broker 拒绝非登记 unit/非白名单操作')
        return run_process(argv,timeout=60,max_output_bytes=256*1024,cancel_event=cancel_event)
    return endpoint(dispatch,prefix='mach-service-',request_limit=8192,response_limit=2*1024*1024,timeout=65)


def command(socket_path, argv):
    return call(socket_path,{'argv':argv},request_limit=8192,response_limit=2*1024*1024,timeout=65)
