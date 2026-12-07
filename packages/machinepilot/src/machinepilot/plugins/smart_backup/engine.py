"""restic 后端；新目录恢复，保留/回收独立授权，数据库需一致性契约。"""
import json
import os
from pathlib import Path
import shutil
import sqlite3
import time
from urllib.parse import quote

from machinepilot.config import ConfigError, atomic_json
from machinepilot.core.models import ActionPlan, ExecutionResult


def _base(resource,context,*,write=False):
    policy=resource.policy
    repository=policy['repository']
    if repository.startswith('/'):
        repository_path=context.path(repository,write=write)
        source=Path(resource.path)
        if repository_path==source or repository_path.is_relative_to(source) or source.is_relative_to(repository_path):
            raise ConfigError('备份仓库不能与源范围重叠')
    else:
        context.need('network')
        if '@' in repository.split('://')[-1].split('/')[0] and '://' in repository:
            raise ConfigError('仓库 URL 不应内嵌密码；使用环境变量或受控凭据文件')
    env={}
    if policy.get('password_env'):
        env['RESTIC_PASSWORD']=context.secret(policy['password_env'])
    elif policy.get('password_file'):
        path=context.path(policy['password_file'])
        if not path.is_file() or path.is_symlink() or path.stat().st_mode & 0o077:
            raise ConfigError('密码引用需要当前用户私有的普通文件')
        env['RESTIC_PASSWORD_FILE']=str(path)
    else:
        raise ConfigError('需要 password_env 或 password_file 凭据引用')
    env['RESTIC_CACHE_DIR']=str(context.state.state/'restic-cache')
    executable=shutil.which('restic')
    if not executable:
        raise ConfigError('未安装 restic；先完成用户级后端 setup')
    # 只读仓库不隐式创建 restic lock；本平台仍持有资源路径租约，外部 writer 不在该租约内。
    return [executable,'--repo',repository,'--json',*(['--no-lock'] if not write else [])],env


def _json(result):
    if result['returncode']:
        raise ConfigError(f'restic 未成功（退出码 {result["returncode"]}）；不将部分备份/锁冲突当作成功')
    text=result['stdout'].strip()
    try:
        return json.loads(text)
    except ValueError:
        return [json.loads(line) for line in text.splitlines() if line.strip()]


def _databases(root):
    found=[];count=0
    for base,dirs,files in os.walk(root,followlinks=False):
        dirs[:]=[name for name in dirs if name not in {'.git','node_modules','.venv','__pycache__'} and not (Path(base)/name).is_symlink()]
        count+=len(files)+len(dirs)
        if count>20000:raise ConfigError('数据库预检超过预算；缩小备份资源')
        for name in files:
            path=Path(base)/name
            if path.suffix.lower() in {'.db','.sqlite','.sqlite3','.duckdb'}:
                if path.is_symlink():raise ConfigError('数据库路径不能是符号链接')
                found.append(path)
    return found


def discover(resource,context):
    root=context.path(resource.path)
    databases=_databases(root)
    return {'root':str(root),'databases':[str(path.relative_to(root)) for path in databases],
            'database_mode':resource.policy.get('database_mode','refuse'),'backend':'restic',
            'backend_available':shutil.which('restic') is not None}


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    mode=resource.policy.get('database_mode','refuse')
    warnings=[]
    if snapshot['databases'] and mode=='refuse':warnings.append('资源包含数据库；需要在线快照或明确静止契约，拒绝直接复制')
    if mode=='quiescent' and not resource.policy.get('database_quiescent',False):warnings.append('未声明数据库已静止，不按文件复制')
    if mode=='sqlite-online' and any(Path(value).suffix.lower()=='.duckdb' for value in snapshot['databases']):warnings.append('DuckDB 不支持 SQLite 在线适配；需要应用导出或静止契约')
    required={'operate':['backup'],'init':['backup'],'check':[],'snapshots':[],'restore':['restore'],'retain':['permanent_delete']}.get(action)
    if required is None:raise ConfigError('未知备份动作')
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
        actions=[{'type':'restic','operation':action}],required_permissions=required,warnings=warnings,
        status='blocked' if (warnings and action=='operate') or not snapshot['backend_available'] else 'ready')


def execute(resource,proposal,context):
    for permission in proposal.required_permissions:context.need(permission)
    command,env=_base(resource,context,write=proposal.action in {'operate','init','retain'})
    policy=resource.policy
    if proposal.action in {'snapshots','check','init'}:
        data=_json(context.command([*command,proposal.action],env=env))
        return ExecutionResult(status='success',data={'result':data},message='restic '+proposal.action+' 已完成')
    if proposal.action=='retain':
        args=['forget','--group-by','host,paths','--tag','machinepilot:'+resource.id,'--keep-daily',str(policy.get('keep_daily',7)),'--keep-weekly',str(policy.get('keep_weekly',4)),'--keep-monthly',str(policy.get('keep_monthly',6))]
        # forget 和 prune 都不可逆；授权包含二者，但失败不会自动重放。
        forgotten=_json(context.command([*command,*args],env=env))
        pruned=_json(context.command([*command,'prune'],env=env))
        checked=_json(context.command([*command,'check'],env=env))
        return ExecutionResult(status='success',data={'forgotten':forgotten,'pruned':pruned,'check':checked})
    if proposal.action=='restore':
        target=policy.get('restore_directory')
        if not target:raise ConfigError('恢复需要明确的新 restore_directory')
        target=context.path(target,write=True)
        if target.exists():raise ConfigError('恢复目标必须尚不存在；不覆盖已有目录')
        requested=policy.get('snapshot_id')
        snapshot=context.state.get('snapshot:'+requested) if requested else context.state.get('last_snapshot')
        if requested and snapshot is None:
            import re
            if not re.fullmatch(r'[a-f0-9]{8,64}',requested):raise ConfigError('snapshot_id 必须为明确快照 ID，不接受 latest 或命令选项')
            records=_json(context.command([*command,'snapshots','--tag','machinepilot:'+resource.id],env=env))
            matches=[item for item in records if item['id'].startswith(requested)]
            if len(matches)!=1:raise ConfigError('快照不存在、不属于该资源或短 ID 不唯一')
            snapshot={'id':matches[0]['id'],'sqlite':[]}
            for path in matches[0].get('paths',[]):
                if '/database-snapshots/' not in path:continue
                mapping=_json(context.command([*command,'dump',snapshot['id'],path.rstrip('/')+'/backup-map.json'],env=env))
                for item in mapping.get('sqlite',[]):
                    for key in ('source','snapshot'):
                        value=Path(item[key])
                        if not value.is_absolute() or '..' in value.parts:raise ConfigError('快照数据库映射含非绝对/上跳路径')
                    snapshot['sqlite'].append(item)
        if not snapshot:raise ConfigError('没有已知成功 snapshot；请先列出并明确选择 snapshot_id')
        target.mkdir(parents=True,mode=0o700)
        restored=_json(context.command([*command,'restore',snapshot['id'],'--target',str(target),'--overwrite','never'],env=env))
        for item in snapshot.get('sqlite',[]):
            staged=target/str(Path(item['snapshot']).relative_to('/'))
            original=target/str(Path(item['source']).relative_to('/'))
            if original.exists():raise ConfigError('数据库恢复目标已存在，不覆盖')
            if staged.is_symlink() or staged.resolve()!=staged or not staged.is_file():raise ConfigError('在线数据库快照缺失或路径不可信')
            from machinepilot.plugins.smart_organizer.engine import _mkdir
            from machinepilot.plugins.clean import directory
            _mkdir(target,original.relative_to(target).parent)
            with directory(original.parent) as descriptor:
                fd=os.open(original.name,os.O_WRONLY|os.O_CREAT|os.O_EXCL|os.O_NOFOLLOW,0o600,dir_fd=descriptor)
            with staged.open('rb') as source,os.fdopen(fd,'wb') as destination:shutil.copyfileobj(source,destination)
        return ExecutionResult(status='success',data={'snapshot':snapshot['id'],'target':str(target),'result':restored})
    root=context.path(resource.path)
    current=discover(resource,context)
    if current['databases']!=proposal.snapshot['databases']:
        raise ConfigError('数据库集合变化；重新预检后再备份')
    args=['backup','--tag','machinepilot:'+resource.id,str(root)]
    for pattern in policy.get('exclude',[]):args+=['--exclude',pattern]
    sqlite=[]
    if current['databases'] and policy.get('database_mode','refuse')=='sqlite-online':
        staging=context.state.state/'database-snapshots'/context.run_id
        staging.mkdir(parents=True,mode=0o700)
        for relative in current['databases']:
            source=root/relative;target=staging/relative
            target.parent.mkdir(parents=True,exist_ok=True)
            deadline=time.monotonic()+30
            def progress(status,remaining,total):
                if time.monotonic()>deadline:raise ConfigError('数据库在线快照超时；未执行普通文件复制')
            with sqlite3.connect('file:'+quote(str(source))+'?mode=ro',uri=True,timeout=5) as live,sqlite3.connect(target) as destination:
                live.backup(destination,pages=256,progress=progress,sleep=0.05)
            sqlite.append({'source':str(source),'snapshot':str(target)})
            for suffix in ('','-wal','-shm','-journal'):args+=['--exclude',str(source)+suffix]
        atomic_json(staging/'backup-map.json',{'sqlite':sqlite})
        args.append(str(staging))
    data=_json(context.command([*command,*args],env=env))
    messages=data if isinstance(data,list) else [data]
    summary=next((item for item in reversed(messages) if item.get('message_type')=='summary'),None)
    if not summary or not summary.get('snapshot_id'):raise ConfigError('restic 没有返回成功 snapshot，不伪造完成')
    snapshot_record={'id':summary['snapshot_id'],'sqlite':sqlite,'at':time.time()}
    context.state.set('last_snapshot',snapshot_record)
    context.state.set('snapshot:'+summary['snapshot_id'],snapshot_record)
    return ExecutionResult(status='success',message='版本化快照已完成',data={'snapshot_id':summary['snapshot_id'],'summary':summary,'sqlite':sqlite})
