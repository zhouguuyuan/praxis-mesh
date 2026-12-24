"""仅管理已存在的 rootless Compose 标签容器；不把 Docker socket 交给 worker。"""
import json
import os
from pathlib import Path
import re
import shutil
import stat
import tempfile
from contextlib import contextmanager

from machinepilot.config import ConfigError
from machinepilot.process import run_process
from .rpc import endpoint


PROJECT='com.docker.compose.project'
SERVICE='com.docker.compose.service'
FILES='com.docker.compose.project.config_files'


def contract(resource):
    policy=resource.policy
    if not resource.permissions.read_content:raise ConfigError('Compose 登记文件关联需要 read_content 授权')
    path=Path(policy.get('compose_file',''))
    roots=[resource.path,*resource.permissions.read_paths]
    if not path.is_absolute() or path.resolve()!=path or not path.is_file() or not any(root and path.is_relative_to(Path(root)) for root in roots):
        raise ConfigError('Compose 文件必须在明确授权的无链接资源路径内')
    project,service=policy.get('compose_project',''),policy.get('service','')
    if not all(re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}',value) for value in (project,service)):
        raise ConfigError('Compose 需要明确 compose_project 和 service 标签，不隐式创建部署')
    host=policy.get('docker_host','')
    if not host.startswith('unix://'):raise ConfigError('需要显式 rootless docker_host=unix:///run/user/UID/docker.sock')
    socket=Path(host.removeprefix('unix://'))
    runtime=Path('/run/user')/str(os.getuid())
    if not socket.is_absolute() or socket.resolve()!=socket or not socket.is_relative_to(runtime):
        raise ConfigError('只接受当前用户 /run/user/UID 内的 rootless socket；不接受 rootful/TCP Docker')
    try:info=socket.stat()
    except OSError as error:raise ConfigError('登记的 rootless Docker socket 不存在或不可读') from error
    if not stat.S_ISSOCK(info.st_mode) or info.st_uid!=os.getuid():raise ConfigError('Docker socket 不是当前用户拥有的 Unix socket')
    executable=shutil.which('docker')
    if not executable:raise ConfigError('缺少 docker CLI；不自动安装或启动 Docker')
    return path,project,service,host,executable


@contextmanager
def broker(resource,*,write=False,cancel_event=None):
    path,project,service,host,executable=contract(resource)
    # 不读取 ~/.docker 的凭据或默认 context，也不执行 Compose 文件中的 include/env_file/build。
    with tempfile.TemporaryDirectory(prefix='mach-docker-config-') as configuration:
        prefix=[executable,'--config',configuration,'--host',host]
        def command(args):
            result=run_process([*prefix,*args],env={key:value for key,value in os.environ.items() if key in {'PATH','LANG','LC_ALL'}},timeout=30,max_output_bytes=256*1024,cancel_event=cancel_event)
            if result['returncode']:raise ConfigError('rootless Docker 固定操作未完成；不记录可能含凭据的原始 stderr，不重试')
            return result
        def containers():
            options=json.loads(command(['info','--format','{{json .SecurityOptions}}'])['stdout'])
            if not isinstance(options,list) or not any('rootless' in str(value) for value in options):raise ConfigError('登记 Docker daemon 未证明为 rootless，拒绝管理')
            ids=command(['ps','--all','--no-trunc','--filter','label='+PROJECT+'='+project,'--filter','label='+SERVICE+'='+service,'--format','{{.ID}}'])['stdout'].splitlines()
            if len(ids)>64 or any(not re.fullmatch(r'[a-f0-9]{64}',value) for value in ids):raise ConfigError('容器身份格式/数量超过登记预算')
            if not ids:return []
            template='{"ID":{{json .Id}},"State":{{json .State.Status}},"Labels":{{json .Config.Labels}}}'
            rows=[json.loads(line) for line in command(['inspect','--format',template,*ids])['stdout'].splitlines()]
            if {row.get('ID') for row in rows}!=set(ids):raise ConfigError('Docker 返回的容器身份不完整')
            for row in rows:
                labels=row.get('Labels') or {}
                if labels.get(PROJECT)!=project or labels.get(SERVICE)!=service or labels.get(FILES)!=str(path):
                    raise ConfigError('现有容器标签与登记项目/service/单一 Compose 文件不匹配，不接管')
            return rows
        def dispatch(value):
            argv=value.get('argv')
            fixed=['docker','compose','--file',str(path)]
            if set(value)!={'argv'} or not isinstance(argv,list) or argv[:4]!=fixed:raise ConfigError('Compose 接口拒绝未登记命令')
            suffix=argv[4:]
            if suffix==['ps','--format','json',service]:
                return {'returncode':0,'stdout':json.dumps(containers()),'stderr':'','truncated':False}
            if not write or not resource.permissions.service_restart or suffix not in [[action,service] for action in ('start','stop','restart')]:
                raise ConfigError('Compose 恢复未授权；只支持已有容器的 start/stop/restart，不支持 up/build/exec')
            rows=containers()
            if not rows:raise ConfigError('没有与登记标签匹配的已部署容器；不自动创建服务')
            return command(['container',suffix[0],*[row['ID'] for row in rows]])
        with endpoint(dispatch,prefix='mach-compose-',request_limit=8192,response_limit=2*1024*1024,timeout=65) as socket_path:
            yield socket_path
