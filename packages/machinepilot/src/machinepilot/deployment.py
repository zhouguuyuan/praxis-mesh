"""统一控制台唯一 unit 生产者；只切换 Web，不操作业务 service/timer。"""
import json
import os
from pathlib import Path
import sys
import tempfile
import time
from urllib.request import build_opener,ProxyHandler
from urllib.error import URLError

from .config import ConfigError,atomic_json,read_json
from .layout import Layout,launch_argv
from .process import run_process
from .store import write_lock

UNIT='mach-clean-web.service'
MARKER='# Managed by MachinePilot Console\n'


def quote(value):return json.dumps(str(value).replace('%','%%'),ensure_ascii=False)


def console_unit(layout=None,settings=None):
    layout=layout or Layout.resolve()
    path=layout.paths.config/'console.json'
    if settings is None:
        if not path.is_file():return None
        settings=read_json(path)
    if set(settings)!={'version','enabled','python','port'} or settings['version']!=1 or settings['enabled'] is not True:
        raise ConfigError('统一控制台部署配置不合法；不静默退回旧 Web')
    python=Path(settings['python'])
    if not python.is_absolute() or not python.is_file() or type(settings['port']) is not int or not 1024<=settings['port']<=65535:
        raise ConfigError('统一控制台需要有效绝对 Python 路径与1024至65535端口')
    argv=launch_argv('daemon','--port',settings['port'],python=python,home=layout.paths.home)
    writable=[layout.paths.config,layout.paths.state,layout.data]
    return MARKER+'[Unit]\nDescription=MachinePilot unified local console and scheduler\n\n[Service]\nType=simple\n'+ \
        'ExecStart='+' '.join(quote(value).replace('$','$$') for value in argv)+'\n'+ \
        'Environment="PATH='+str(Path.home()/'.local/bin')+':/usr/local/bin:/usr/bin:/bin"\n'+ \
        'Environment=MACH_DAEMON_UNIT='+UNIT+'\nEnvironment=MACH_RPC_DIR=%t/machinepilot\n'+ \
        'Environment=TC_ACTIVITY_SOURCE=systemd\nRuntimeDirectory=machinepilot\nRuntimeDirectoryMode=0700\n'+ \
        'Restart=on-failure\nRestartSec=5\nNoNewPrivileges=true\nPrivateTmp=true\nProtectSystem=strict\n'+ \
        'ReadWritePaths='+' '.join(quote(path) for path in writable)+'\n'+ \
        'MemoryHigh=512M\nMemoryMax=1G\nCPUQuota=100%\nUMask=0077\nTimeoutStopSec=30s\n\n[Install]\nWantedBy=default.target\n'


def write_text(path,text):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
    descriptor,temporary=tempfile.mkstemp(prefix='.'+path.name+'-',dir=path.parent)
    try:
        with os.fdopen(descriptor,'w') as stream:
            stream.write(text);stream.flush();os.fsync(stream.fileno())
        os.replace(temporary,path)
    finally:
        if os.path.exists(temporary):os.unlink(temporary)


def systemctl(*args,check=True):
    result=run_process(['/usr/bin/systemctl','--user',*args],timeout=40,max_output_bytes=32768)
    if check and result['returncode']:raise ConfigError('Web unit 操作失败：'+str(args)+' '+result['stderr'][-2000:])
    return result


def ready(port):
    opener=build_opener(ProxyHandler({}))
    deadline=time.monotonic()+20
    error=None
    while time.monotonic()<deadline:
        try:
            with opener.open('http://127.0.0.1:'+str(port)+'/api/session',timeout=2) as reply:
                value=json.load(reply)
            if value.get('api_version')==1:return
        except (OSError,URLError,ValueError) as caught:error=caught
        time.sleep(.2)
    raise ConfigError('统一 Web 未在限时内通过真实 HTTP 检查：'+str(error))


def install(layout=None,*,python=None,port=None):
    layout=layout or Layout.resolve()
    if layout.paths.home:raise ConfigError('安装真实 user unit 不接受隔离 --home；fixture 用 mach serve 临时端口')
    config=layout.paths.config/'console.json';record=layout.paths.state/'console-deployment.json'
    target=Path.home()/'.config/systemd/user'/UNIT
    with write_lock(layout.paths.state/'console-deploy'):
        if target.is_symlink():raise ConfigError('Web unit 是符号链接，不覆盖')
        old=target.read_text() if target.exists() else None
        if old and not old.startswith(('# Managed by MachinePilot Clean\n',MARKER)):
            raise ConfigError('现有 Web unit 不属于 MachinePilot，不覆盖')
        if config.exists():raise ConfigError('统一控制台已安装；使用现有服务或先显式 console rollback，不覆盖回退点')
        from .core.state import State
        with State(layout.paths.state) as state:
            if state.db.execute("SELECT 1 FROM runs WHERE status IN ('pending','running') LIMIT 1").fetchone():raise ConfigError('平台任务仍在途，暂不切换 Web')
        settings={'version':1,'enabled':True,'python':str(Path(python or sys.executable).absolute()),
                  'port':port or (read_json(layout.clean_config).get('port',8787) if layout.clean_config.exists() else 8787)}
        text=console_unit(layout,settings)
        for path in (layout.paths.config,layout.paths.state,layout.data):path.mkdir(parents=True,exist_ok=True,mode=0o700)
        stage=layout.paths.state/'console-unit-stage'/UNIT;write_text(stage,text)
        verified=run_process(['/usr/bin/systemd-analyze','--user','verify',str(stage)],timeout=20,max_output_bytes=32768)
        if verified['returncode']:raise ConfigError('统一 Web unit 语法检查失败：'+verified['stderr'])
        previous={'unit':old,'enabled':systemctl('is-enabled',UNIT,check=False)['stdout'].strip(),
                  'active':systemctl('is-active',UNIT,check=False)['stdout'].strip()=='active'}
        atomic_json(record,{'status':'installing','previous':previous,'settings':settings,'unit':text})
        try:
            atomic_json(config,settings);write_text(target,text)
            systemctl('daemon-reload');systemctl('enable',UNIT);systemctl('restart',UNIT)
            ready(settings['port'])
        except BaseException as error:
            failure={'status':'failed','previous':previous,'settings':settings,'unit':text,'error':str(error)}
            atomic_json(record,failure)
            try:
                _restore(target,config,previous)
            except Exception as restore_error:
                failure['rollback_error']=str(restore_error);atomic_json(record,failure)
                raise ConfigError('统一 Web 切换失败且旧入口恢复未确认：'+str(restore_error)) from error
            raise
        atomic_json(record,{'status':'completed','previous':previous,'settings':settings,'unit':text})
        return {'status':'success','url':'http://127.0.0.1:'+str(settings['port']),'unit':UNIT,'business_timers_changed':False}


def _restore(target,config,previous):
    systemctl('stop',UNIT)
    if previous['unit'] is None:target.unlink(missing_ok=True)
    else:write_text(target,previous['unit'])
    config.unlink(missing_ok=True)
    systemctl('daemon-reload')
    if previous['enabled'] in {'enabled','enabled-runtime'}:systemctl('enable',UNIT)
    else:systemctl('disable',UNIT,check=False)
    if previous['active']:systemctl('start',UNIT)


def rollback(layout=None):
    layout=layout or Layout.resolve()
    if layout.paths.home:raise ConfigError('真实 Web 回退不接受隔离 --home')
    config=layout.paths.config/'console.json';record=layout.paths.state/'console-deployment.json'
    target=Path.home()/'.config/systemd/user'/UNIT
    with write_lock(layout.paths.state/'console-deploy'):
        saved=read_json(record)
        if saved['status']!='completed' or target.is_symlink() or target.read_text()!=saved['unit'] or read_json(config)!=saved['settings']:
            raise ConfigError('Web 部署记录或 unit 已变化，拒绝覆盖未知修改')
        from .core.state import State
        with State(layout.paths.state) as state:
            if state.db.execute("SELECT 1 FROM runs WHERE status IN ('pending','running') LIMIT 1").fetchone():raise ConfigError('平台任务仍在途，不能停止 daemon 回退')
        _restore(target,config,saved['previous'])
        saved['status']='rolled_back';atomic_json(record,saved)
        return {'status':'success','business_timers_changed':False,'restored':'previous-web-unit'}


def snapshot(layout=None, *, port=None, probe=True):
    """只读部署诊断。临时 --home 不查询/管理真实 unit；HTTP 验证实例身份。"""
    import getpass
    import importlib.metadata
    import shlex
    import shutil
    import socket
    import subprocess
    from . import __version__
    layout = layout or Layout.resolve()
    config = layout.paths.config / 'console.json'
    settings = read_json(config) if config.is_file() else {}
    port = port or settings.get('port', 8787)
    if type(port) is not int or not 1 <= port <= 65535:
        raise ConfigError('诊断端口必须在1–65535')
    try:
        installed = importlib.metadata.version('machinepilot')
    except importlib.metadata.PackageNotFoundError:
        installed = None
    manager = {'available': False, 'active': 'unknown', 'enabled': 'unknown', 'linger': 'unknown'}
    def command(argv):
        try:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=5, check=False)
            return result.returncode, result.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            return 127, ''
    if not layout.paths.home:
        manager['available'] = command(['systemctl', '--user', 'show-environment'])[0] == 0
        if manager['available']:
            manager['active'] = command(['systemctl', '--user', 'is-active', UNIT])[1] or 'unknown'
            manager['enabled'] = command(['systemctl', '--user', 'is-enabled', UNIT])[1] or 'unknown'
            code, value = command(['loginctl', 'show-user', getpass.getuser(), '-p', 'Linger', '--value'])
            if code == 0 and value in {'yes', 'no'}: manager['linger'] = value
    health = {'status': 'unknown'}
    if probe:
        try:
            opener = build_opener(ProxyHandler({}))
            with opener.open(f'http://127.0.0.1:{port}/api/settings', timeout=3) as response:
                body = json.load(response)
            if body.get('paths', {}).get('config') != str(layout.paths.config):
                raise ValueError('端口不属于当前配置目录')
            health = {'status': 'ready', 'version': body.get('version')}
        except (OSError, ValueError) as error:
            health = {'status': 'unreachable', 'error': str(error)}
    else:
        health = {'status': 'ready', 'version': __version__}
    base = shlex.join(launch_argv(home=layout.paths.home))
    diagnostics = []
    if probe and health['status'] != 'ready': diagnostics.append('服务不可达或实例身份不匹配；先以前台 serve --no-scheduler 诊断，不启动业务调度')
    if not manager['available']: diagnostics.append('无可用用户级 systemd 或当前为隔离实例；使用前台 serve，不自动 sudo/安装系统服务')
    if not shutil.which('bwrap'): diagnostics.append('未找到 bubblewrap；安装发行版 bubblewrap 后按 README 验证非特权 namespace；不降低隔离')
    if manager['linger'] == 'no' and os.environ.get('SSH_CONNECTION'): diagnostics.append('SSH 退出后可能停止服务；确需常驻时显式 loginctl enable-linger $USER')
    if installed and health.get('version') and installed != health['version']: diagnostics.append('运行版本与安装版本不同；结束在途任务后只重启 Web unit')
    return {'schema':'machinepilot.deployment/1', 'installed_version':installed, 'running_version':health.get('version'),
            'mode':'isolated-foreground' if layout.paths.home else 'systemd-user' if os.environ.get('INVOCATION_ID') else 'foreground',
            'listen':f'127.0.0.1:{port}', 'exposure':'loopback-only', 'data_home':str(layout.data),
            'unit':None if layout.paths.home else UNIT, 'service_manager':manager, 'health':health,
            'isolation':{'bwrap_found':bool(shutil.which('bwrap')), 'namespace_verified':False},
            'diagnostics':diagnostics, 'commands':{
                'doctor':f'{base} console doctor --port {port}', 'foreground':f'{base} serve --port {port} --no-scheduler',
                'tunnel':f'ssh -N -L {port}:127.0.0.1:{port} {getpass.getuser()}@{socket.gethostname()}',
                'rollback':f'{base} console rollback' if not layout.paths.home else '隔离实例无需恢复宿主 unit；停止前台进程即可',
                'logs':f'journalctl --user -u {UNIT} -n 100' if not layout.paths.home else '查看持有前台进程的终端 stderr'},
            'business_timers_changed':False}
