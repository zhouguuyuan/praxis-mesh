"""只读关联开发资源；年龄不等于任务完成，不直接删除或整合。"""
import json
from pathlib import Path
import time

import psutil

from machinepilot.core.models import ActionPlan, ExecutionResult


def host_ports(root):
    values=[];unknown=False
    try:
        for item in psutil.net_connections(kind='inet'):
            if item.status!='LISTEN':continue
            try:
                cwd=Path(psutil.Process(item.pid).cwd()) if item.pid else None
                if cwd and (cwd==Path(root) or cwd.is_relative_to(Path(root))):
                    values.append({'address':str(item.laddr.ip),'port':item.laddr.port,'pid':item.pid,'status':item.status,'project_path':str(cwd)})
                    if len(values)>=256:break
            except (psutil.Error,OSError):unknown=True
    except (psutil.Error,OSError):unknown=True
    if unknown:values.append({'status':'unavailable','reason':'部分监听连接无法读取进程归属，未当作该工作空间端口'})
    return values


def discover(resource, context):
    root = context.path(resource.path)
    policy = resource.policy
    maximum = min(policy.get('max_directories',5000), 20000)
    depth_limit = min(policy.get('max_depth',3), 8)
    excluded = set(policy.get('exclude',['.git','node_modules','.venv','__pycache__']))
    stack, visited = [(root,0)], 0
    projects, environments, errors, proposals = [], [], [], []
    entry_count=0
    deadline=time.monotonic()+policy.get('scan_seconds',10)
    while stack:
        directory, depth = stack.pop()
        visited += 1
        if visited > maximum:
            return {'status':'incomplete','projects':projects,'environments':environments,'errors':errors,'proposals':proposals,'examined_directories':visited-1}
        try:
            entries = {}
            for path in directory.iterdir():
                entry_count+=1
                if entry_count>policy.get('max_entries',20000) or time.monotonic()>deadline:
                    return {'status':'incomplete','projects':projects,'environments':environments,'errors':errors,'proposals':proposals,'reason':'目录项/时间预算耗尽','examined_directories':visited}
                entries[path.name]=path
            if 'pyvenv.cfg' in entries:
                environments.append({'path':str(directory),'project':None,'status':'unassociated'})
                continue
            markers = [name for name in ('pyproject.toml','package.json','.git','Cargo.toml','go.mod') if name in entries]
            if markers:
                item = {'path':str(directory),'markers':markers,'git':None,'environments':[],'inactive_days':round((time.time()-directory.stat().st_mtime)/86400,1),'task_state':'unknown'}
                for name in ('.venv','venv'):
                    if (directory/name/'pyvenv.cfg').is_file() and not (directory/name).is_symlink():
                        item['environments'].append(str(directory/name))
                        environments.append({'path':str(directory/name),'project':str(directory),'status':'associated'})
                if '.git' in markers:
                    result = context.command(['git','-c','core.fsmonitor=false','-c','core.hooksPath=/dev/null','-C',str(directory),'status','--porcelain=v1','-z','--untracked-files=no'],timeout=15)
                    if result['returncode']:
                        item['git']={'status':'unknown','reason':'git status 失败'}
                    else:
                        dirty = bool(result['stdout'])
                        worktrees = context.command(['git','-c','core.fsmonitor=false','-C',str(directory),'worktree','list','--porcelain'],timeout=15)
                        item['git']={'status':'dirty' if dirty else 'clean','worktrees':worktrees['stdout'] if worktrees['returncode']==0 else None}
                        if dirty:
                            proposals.append({'target_plugin':'smart-git','path':str(directory),'reason':'存在跟踪文件未保存修改；需在隔离工作区审查，不直接覆盖原目录','execution_authorized':False})
                projects.append(item)
                if any(name in markers for name in ('pyproject.toml','package.json','Cargo.toml','go.mod')):
                    proposals.append({'target_plugin':'smart-backup','path':str(directory),'reason':'项目声明与源代码适合版本化备份；需用户指定仓库、数据库一致性和独立备份授权','execution_authorized':False})
            if depth < depth_limit:
                for path in entries.values():
                    if path.name not in excluded and not path.is_symlink() and path.is_dir():
                        stack.append((path,depth+1))
        except (OSError, ValueError) as error:
            errors.append({'path':str(directory),'error':str(error)})
    for environment in environments:
        if not environment['project']:
            proposals.append({'target_plugin':'smart-clean','path':environment['path'],'reason':'尚未关联项目，仅建议复核；未证明闲置或可删除','execution_authorized':False})
    agents=[]
    for value in policy.get('agent_state_paths',[]):
        try:
            path=context.path(value,content=True)
            if path.stat().st_size>131072:
                raise ValueError('状态文件超过预算')
            data=json.loads(path.read_text())
            agents.append({'path':str(path),'status':data.get('status','unknown') if isinstance(data,dict) else 'unknown'})
        except (OSError,ValueError) as error:
            agents.append({'path':value,'status':'unknown','reason':str(error)})
    ports=[]
    if policy.get('ports',True):
        ports=getattr(context,'host_ports',None)
        if ports is None:
            ports=[{'status':'unavailable','reason':'未提供宿主关联端口采样；隔离网络不能代表宿主'}]
    return {'status':'partial' if errors else 'complete','projects':projects,'environments':environments,'agent_states':agents,'ports':ports,'errors':errors,'proposals':proposals,'examined_directories':visited}


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
                      actions=[{'type':'record_relationships'}],status='incomplete' if snapshot['status']=='incomplete' else 'ready')


def execute(resource,proposal,context):
    context.state.set('workspace',proposal.snapshot)
    return ExecutionResult(status='partial' if proposal.snapshot.get('errors') else 'success',message='关联及提案已保存；未删除、合并或自动注册授权',data=proposal.snapshot)
