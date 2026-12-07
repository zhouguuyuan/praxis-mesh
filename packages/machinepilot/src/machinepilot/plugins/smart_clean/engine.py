"""统一插件适配：普通隔离复用原引擎，专业清理由独立成熟入口负责。"""
import os
import time
from pathlib import Path

from machinepilot.config import ConfigError, default_policy
from machinepilot.core.models import ActionPlan, ExecutionResult
from machinepilot.plugins import clean
from machinepilot.plugins.smart_organizer import engine as organizer


def _native(resource):
    policy=default_policy('clean')
    policy.update({key:value for key,value in resource.policy.items() if key in policy})
    return {'id':resource.id,'plugin':'clean','backend':'native','path':resource.path,'policy':policy,'enabled':resource.enabled,
            'authorization':{'trash':resource.permissions.trash,'ai':resource.permissions.ai}}


def discover(resource,context):
    context.path(resource.path)
    deadline=time.monotonic()+resource.policy.get('scan_seconds',10)
    snapshot=clean.plan(_native(resource))
    directories=[]
    with os.scandir(resource.path) as entries:
        for examined,entry in enumerate(entries,1):
            if examined>resource.policy.get('max_entries',100000) or time.monotonic()>deadline:
                raise ConfigError('根目录结构扫描超过目录项/时间预算；缩小资源范围')
            if entry.is_dir(follow_symlinks=False) and not entry.name.startswith('.machinepilot-'):
                directories.append(entry.name)
                if len(directories)>2000:raise ConfigError('根目录结构超过部署预算；缩小范围')
    directories.sort()
    baseline=context.state.get('clean_structure')
    snapshot['structure']=directories
    snapshot['unknown_directories']=sorted(set(directories)-set(baseline)) if baseline is not None else []
    snapshot['approved_structure']=baseline if baseline is not None else directories
    return snapshot


def plan(resource,context,action='operate'):
    snapshot=discover(resource,context)
    mode=resource.policy.get('mode','trash')
    drift=resource.policy.get('drift_review',True) and bool(snapshot['unknown_directories'])
    if drift:
        unknown=set(snapshot['unknown_directories'])
        candidates=snapshot.get('candidates',[])
        snapshot['candidates']=[item for item in candidates if Path(item['relative_path']).parts[0] not in unknown]
        snapshot['withheld_candidates']=len(candidates)-len(snapshot['candidates'])
        snapshot['candidate_bytes']=sum(item['bytes'] for item in snapshot['candidates'])
    ready=snapshot['status']=='ready'
    return ActionPlan(resource_id=resource.id,plugin=resource.plugin,action=action,configuration=resource.model_dump(mode='json'),snapshot=snapshot,
        actions=snapshot.get('candidates',[]),required_permissions=['trash'] if mode=='trash' else ['archive','write'],
        status=('ready' if snapshot.get('candidates') else 'unchanged') if ready else 'incomplete',
        warnings=['新目录内候选原位保留，等待局部复核；已批准范围继续执行'] if drift else [])


def accept_structure(resource,context,directories):
    snapshot=discover(resource,context)
    if not isinstance(directories,list) or directories!=snapshot['structure']:
        raise ConfigError('目录结构已变化，请重新探测并核对后批准')
    context.state.set('clean_structure',directories)
    return {'status':'success','approved_structure':directories,'executed':False,'permissions_changed':False}


def execute(resource,proposal,context):
    mode=resource.policy.get('mode','trash')
    if mode=='trash':
        context.need('trash')
        result=clean.apply(_native(resource),context.state,context.run_id,preview=proposal.snapshot)
        context.state.set('clean_structure',proposal.snapshot['approved_structure'])
        status=result['status'] if result['status'] in {'success','partial','failed'} else 'blocked'
        return ExecutionResult(status=status,message='隔离不释放同盘空间；可按运行记录恢复',data=result,undo_available=bool(result.get('moved')))
    context.need('archive');context.need('write')
    if resource.policy.get('archive_directory') and resource.policy['archive_directory']!='.machinepilot-archive':
        raise ConfigError('首版归档固定使用根内 .machinepilot-archive，不能隐式写外部目录')
    actions=[{'source':item['relative_path'],'destination':str(Path('.machinepilot-archive')/context.run_id/item['relative_path']),
              'identity':item['identity'],'bytes':item.get('size',item['identity'][2])} for item in proposal.actions]
    archived=ActionPlan(resource_id=resource.id,plugin=resource.plugin,configuration=resource.model_dump(mode='json'),
        snapshot={'root_identity':clean.identity(Path(resource.path).stat())[:2],'unknown':[]},actions=actions)
    result=organizer.execute(resource,archived,context)
    context.state.set('clean_structure',proposal.snapshot['approved_structure'])
    return result


def undo(resource,source_run,context):
    if context.state.trash_list(source_run):
        context.need('restore')
        result=clean.restore(context.state,source_run)
        return ExecutionResult(status=result['status'] if result['status'] in {'success','partial','failed'} else 'blocked',data=result,message='隔离恢复已核对对象，不覆盖冲突')
    context.need('restore')
    return organizer.undo(resource,source_run,context)
