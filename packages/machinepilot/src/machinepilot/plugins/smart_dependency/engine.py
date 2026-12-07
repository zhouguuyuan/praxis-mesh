"""只读盘点；更新在独立副本中验证，只应用受控声明/锁文件。"""
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import stat
import time

from machinepilot.config import ConfigError
from machinepilot.core.models import ActionPlan, ExecutionResult
from machinepilot.plugins.clean import identity, protected, directory, _rename_no_replace, _fsync

FILES={'uv':['pyproject.toml','uv.lock'],'pip':['requirements.txt'],'npm':['package.json','package-lock.json']}
CLI={'python','python3','uv','pip','pip3','node','npm','claude','codex','opencode','docker','git','restic'}


def _environment(resource,context):
    environment={'UV_CACHE_DIR':str(context.state.state/'uv-cache'),'npm_config_cache':str(context.state.state/'npm-cache'),
                 'npm_config_audit':'false','npm_config_fund':'false'}
    if resource.permissions.network:
        environment.update(HTTP_PROXY='http://127.0.0.1:7890',HTTPS_PROXY='http://127.0.0.1:7890',NO_PROXY='127.0.0.1,localhost,::1')
    return environment


def discover(resource,context):
    manager=resource.policy.get('manager','uv')
    root=context.path(resource.path) if resource.path else None
    if manager=='cli':
        executable=resource.policy.get('executable','')
        if executable not in CLI or resource.policy.get('version_args',['--version']) not in (['--version'],['version']):
            raise ConfigError('CLI 盘点只接受已支持工具的 version/--version，不执行任意命令')
        result=context.command([executable,*resource.policy.get('version_args',['--version'])],timeout=15)
        return {'manager':manager,'status':'complete' if result['returncode']==0 else 'unknown','version':result['stdout'].strip(),'updates':'not_checked'}
    if manager=='apt':
        result=context.command(['apt','list','--upgradable'],timeout=30)
        return {'manager':'apt','status':'complete' if result['returncode']==0 else 'unknown','upgradable':result['stdout'],'applied':False,'source':'local apt cache'}
    context.need('read_content')
    if root is None:raise ConfigError('项目依赖盘点需要已登记项目根')
    files={}
    for name in FILES[manager]:
        path=root/name
        if path.is_file() and not path.is_symlink():
            if path.stat().st_size>2*1024*1024:raise ConfigError('依赖文件超过预算')
            files[name]={'identity':identity(path.stat()),'text':path.read_text()}
    if not files:raise ConfigError('未找到对应管理器的项目声明/锁文件')
    head=None
    if (root/'.git').exists():
        git=context.command(['git','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',str(root),'rev-parse','--verify','HEAD'],timeout=15)
        if git['returncode']:raise ConfigError('无法核实项目 HEAD，不进行依赖写回')
        head=git['stdout'].strip()
    result={'manager':manager,'status':'complete','files':files,'head':head,'updates':'not_checked','reason':'未授权网络时仅展示本地声明'}
    if resource.permissions.network:
        if manager=='npm':
            checked=context.command(['npm','outdated','--json','--prefix',str(root)],timeout=45,env=_environment(resource,context))
        else:
            python=root/'.venv/bin/python'
            if not python.is_file():
                result['updates']='unavailable';result['reason']='未找到项目 Python 环境；不读取全局环境代替';return result
            checked=context.command(['uv','pip','list','--outdated','--format','json','--python',str(python)],timeout=45,env=_environment(resource,context))
        try:
            result['updates']=json.loads(checked['stdout']) if checked['stdout'].strip() and checked['returncode'] in ({0,1} if manager=='npm' else {0}) else 'unknown'
        except ValueError:result['updates']='unknown'
    return result


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    targets=resource.policy.get('target_versions',{})
    for name,version in targets.items():
        if not re.fullmatch(r'(?:@[A-Za-z0-9_.-]+/)?[A-Za-z0-9][A-Za-z0-9_.-]*',name) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.+!-]*',version):
            raise ConfigError('更新目标必须为明确的包名与固定版本，不接受命令选项或路径')
    unsupported=snapshot['manager'] in {'apt','cli'} and bool(targets)
    warnings=['系统包/CLI 更新需要独立安装者契约；本插件不隐式提权或替换正在运行的工具'] if unsupported else []
    if targets and not resource.policy.get('validation_commands'):warnings.append('更新需要至少一条已登记验证命令')
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
        actions=[{'type':'isolated-update','targets':targets}] if targets else [],required_permissions=['dependency_update'] if targets else [],
        warnings=warnings,status='blocked' if warnings else ('ready' if targets else 'unchanged'))


def _copy(source,target,budget,*,max_entries=20000,scan_seconds=10):
    total=examined=0;stack=[source];deadline=time.monotonic()+scan_seconds
    excluded={'.git','.venv','venv','node_modules','__pycache__','.machinepilot-trash','.machinepilot-updates'}
    while stack:
        parent=stack.pop()
        with os.scandir(parent) as entries:
            for entry in entries:
                examined+=1
                if examined>max_entries or time.monotonic()>deadline:raise ConfigError('隔离项目副本目录项/时间超预算；没有修改原项目')
                path=Path(entry.path);relative=path.relative_to(source)
                if entry.name in excluded or entry.is_symlink() or protected(str(relative)):continue
                info=entry.stat(follow_symlinks=False)
                if stat.S_ISDIR(info.st_mode):stack.append(path);continue
                if not stat.S_ISREG(info.st_mode) or info.st_nlink!=1:continue
                destination=target/relative;destination.parent.mkdir(parents=True,exist_ok=True)
                with directory(path.parent) as descriptor:
                    fd=os.open(path.name,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,dir_fd=descriptor)
                with os.fdopen(fd,'rb') as original,destination.open('xb') as copied:
                    if os.fstat(original.fileno()).st_nlink!=1 or identity(os.fstat(original.fileno()))!=identity(info):raise ConfigError('复制前源文件变化，保留原项目')
                    while chunk:=original.read(min(1048576,max(1,budget-total+1))):
                        total+=len(chunk)
                        if total>budget or time.monotonic()>deadline:raise ConfigError('隔离项目副本字节/时间超预算；没有修改原项目')
                        copied.write(chunk)
                    if identity(os.fstat(original.fileno()))!=identity(info):raise ConfigError('复制期间源文件变化，保留原项目')
                destination.chmod(stat.S_IMODE(info.st_mode)&0o777)
                os.utime(destination,ns=(info.st_atime_ns,info.st_mtime_ns))


def execute(resource,proposal,context):
    if not proposal.actions:return ExecutionResult(status='success',message='只读依赖盘点完成',data=proposal.snapshot)
    context.need('dependency_update')
    root=context.path(resource.path,write=True)
    manager=resource.policy.get('manager','uv')
    if manager not in FILES:raise ConfigError('此管理器没有已授权的隔离更新适配')
    if not resource.policy.get('validation_commands'):raise ConfigError('没有登记验证命令')
    target_versions=proposal.actions[0]['targets']
    before=proposal.snapshot['files']
    for name,saved in before.items():
        path=root/name
        if path.is_symlink() or identity(path.stat())!=saved['identity'] or path.read_text()!=saved['text']:raise ConfigError('源声明/锁文件已变化，旧更新计划失效')
    parent=context.state.state/'updates';parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent,prefix='candidate-') as temporary:
        candidate=Path(temporary)
        _copy(root,candidate,resource.policy.get('max_workspace_bytes',268435456),max_entries=resource.policy.get('max_workspace_entries',20000),scan_seconds=resource.policy.get('workspace_scan_seconds',10))
        commands=[]
        offline=[] if resource.permissions.network else ['--offline']
        if manager=='uv':
            commands=[['uv','add','--no-sync','--directory',str(candidate),*offline,*[name+'=='+version for name,version in target_versions.items()]],
                      ['uv','sync','--locked','--directory',str(candidate),*offline]]
        elif manager=='npm':
            commands=[['npm','install','--package-lock-only','--ignore-scripts','--prefix',str(candidate),*offline,*[name+'@'+version for name,version in target_versions.items()]],
                      ['npm','ci','--ignore-scripts','--prefix',str(candidate),*offline]]
        else:
            input_file=candidate/'.machinepilot-requirements.in'
            lines=before['requirements.txt']['text'].splitlines()
            for name,version in target_versions.items():
                lines=[line for line in lines if not re.match(r'^'+re.escape(name)+r'(?:\s|[=<>!~\[])',line,re.I)]
                lines.append(name+'=='+version)
            input_file.write_text('\n'.join(lines)+'\n')
            python=candidate/'.venv/bin/python'
            commands=[['uv','venv','--python',sys.executable,str(candidate/'.venv'),*offline],
                      ['uv','pip','compile',str(input_file),'-o',str(candidate/'requirements.txt'),'--no-header','--no-annotate','--emit-find-links','--emit-index-url',*offline],
                      ['uv','pip','install','--python',str(python),'-r',str(candidate/'requirements.txt'),*offline]]
        logs=[]
        environment=_environment(resource,context)
        for argv in [*commands,*resource.policy['validation_commands']]:
            if not isinstance(argv,list) or not argv or any(not isinstance(arg,str) for arg in argv):raise ConfigError('验证命令必须为 argv 数组，不接受隐式 shell')
            argv=[str(candidate/'.venv/bin/python') if value=='{python}' else value for value in argv]
            result=context.command(argv,cwd=candidate,env=environment,timeout=resource.policy.get('timeout_seconds',600))
            logs.append({'argv':argv,'returncode':result['returncode'],'stdout':result['stdout'][-8000:],'stderr':result['stderr'][-4000:]})
            if result['returncode']:
                return ExecutionResult(status='failed',message='隔离更新/验证失败；原项目未修改',data={'steps':logs})
        changes=[]
        for name in FILES[manager]:
            output=candidate/name
            if output.is_file():
                if output.is_symlink() or output.stat().st_size>2*1024*1024:raise ConfigError('生成的依赖文件不可信/超预算')
                text=output.read_text()
                if name not in before or text!=before[name]['text']:changes.append((name,text))
        if proposal.snapshot.get('head'):
            current=context.command(['git','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',str(root),'rev-parse','--verify','HEAD'],timeout=15)
            if current['returncode'] or current['stdout'].strip()!=proposal.snapshot['head']:
                raise ConfigError('验证期间源 HEAD 已变化；不写回旧依赖结果')
        # 只允许原注册的声明/锁文件写回；每项先保存回退内容并复核输入。
        for name,text in changes:
            path=root/name
            if name in before and (identity(path.stat())!=before[name]['identity'] or path.read_text()!=before[name]['text']):raise ConfigError('验证期间原声明变化；不覆盖并行工作')
            if name not in before and path.exists():raise ConfigError('验证期间出现新的锁文件，不覆盖')
        context.state.set('dependency-undo:'+context.run_id,{'files':before,'applied':{name:text for name,text in changes}})
        applied=[]
        try:
            for name,text in changes:
                from machinepilot.core.files import replace_checked
                replace_checked(root,name,text,before.get(name),run_id=context.run_id)
                applied.append(name)
        except OSError as error:
            return ExecutionResult(status='partial',message='部分依赖文件已写回；可按本次记录撤销，不自动重放',data={'applied':applied,'error':str(error),'steps':logs},undo_available=bool(applied))
        return ExecutionResult(status='success',message='隔离验证通过，声明/锁文件已应用；未自动替换原运行环境',data={'applied':applied,'steps':logs},undo_available=bool(applied))


def undo(resource,source_run,context):
    context.need('dependency_update')
    saved=context.state.get('dependency-undo:'+source_run)
    if not saved:raise ConfigError('没有更新撤销记录')
    root=context.path(resource.path,write=True)
    for name,applied in saved['applied'].items():
        path=root/name
        if path.is_symlink() or not path.is_file() or path.read_text()!=applied:raise ConfigError('依赖文件已有后续工作，不覆盖撤销')
    for name in saved['applied']:
        path=root/name
        if name in saved['files']:
            original=saved['files'][name]['text']
            from machinepilot.core.files import replace_checked
            replace_checked(root,name,original,{'identity':identity(path.stat())},run_id=context.run_id)
        else:
            # 新生成锁文件也先移入当前撤销记录，不直接 unlink 并行工作对象。
            from machinepilot.plugins.smart_organizer.engine import _mkdir
            backup=Path('.machinepilot-updates')/context.run_id
            _mkdir(root,backup)
            before=identity(path.stat())
            with directory(root) as source_fd,directory(root/backup) as target_fd:
                _rename_no_replace(name,name,source_fd,target_fd)
                if identity(os.stat(name,dir_fd=target_fd,follow_symlinks=False))!=before:
                    try:_rename_no_replace(name,name,target_fd,source_fd)
                    except OSError:pass
                    raise ConfigError('撤销期间锁文件变化，保留恢复对象')
                _fsync(source_fd,target_fd)
    return ExecutionResult(status='success',message='依赖声明已恢复；没有回滚其他源代码')
