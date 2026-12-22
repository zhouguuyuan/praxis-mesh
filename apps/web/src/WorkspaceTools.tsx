import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { Workspace } from './data';
import { formatTime, statusLabel } from './data';
import { request } from './api';

function ErrorMessage({error}:{error:unknown}) {
  return error?<p className="inline-error" role="alert">{error instanceof Error?error.message:String(error)}</p>:null;
}

export function WorkspaceLifecycle({workspace}:{workspace:Workspace}) {
  const cache=useQueryClient();
  const [preview,setPreview]=useState<{dry_run:boolean;action:string;source_deleted:boolean;artifacts_deleted:boolean}>();
  const refresh=()=>{void cache.invalidateQueries({queryKey:['workspaces']});void cache.invalidateQueries({queryKey:['map',workspace.id]});void cache.invalidateQueries({queryKey:['workspace-cleanup',workspace.id]});};
  const change=useMutation({mutationFn:(status:string)=>request(`/workspaces/${workspace.id}/status`,{method:'POST',body:JSON.stringify({status})}),onSuccess:()=>{setPreview(undefined);refresh();}});
  const recycle=useMutation({mutationFn:(dry_run:boolean)=>request<NonNullable<typeof preview>>(`/workspaces/${workspace.id}/recycle`,{method:'POST',body:JSON.stringify({dry_run})}),onSuccess:data=>{setPreview(data);refresh();}});
  const eligible=workspace.kind==='temporary'&&['idle','archived','recycled'].includes(workspace.status);
  return <section className="run-panel" aria-label="工作空间生命周期"><h2>当前空间的生命周期</h2>
    <p className="hint">有未交付任务时不能闲置、归档或回收。回收只移除可重建地图，保留源文件、Git 修改、任务、日志、记忆和成果。</p>
    <div className="run-controls">{['active','idle','archived'].map(status=><button className="secondary-button" key={status} disabled={change.isPending||workspace.status===status} onClick={()=>change.mutate(status)}>设为{statusLabel(status)}</button>)}
      <button className="secondary-button" disabled={!eligible||recycle.isPending} onClick={()=>recycle.mutate(true)}>预览临时空间回收</button></div>
    <ErrorMessage error={change.error??recycle.error}/>
    {preview&&<div className="memory-record"><p>{preview.action}</p><p>源文件删除：{preview.source_deleted?'是':'否'}；成果删除：{preview.artifacts_deleted?'是':'否'}</p>
      {preview.dry_run?<button className="secondary-button" disabled={!eligible||recycle.isPending} onClick={()=>recycle.mutate(false)}>确认只回收此空间的派生地图</button>:<p>回收已执行；历史记录和用户文件保留。</p>}</div>}
    <ScheduledCleanup workspace={workspace}/>
    <ScheduledObserver workspaceId={workspace.id}/>
  </section>;
}

function ScheduledCleanup({workspace}:{workspace:Workspace}) {
  const cache=useQueryClient();
  const [dryRun,setDryRun]=useState(true);
  const key=['workspace-cleanup',workspace.id];
  const status=useQuery({queryKey:key,queryFn:async()=>{const data=await request<{jobs:Array<{id:string;enabled:boolean;config:{dry_run:boolean}}> }>(`/workspaces/${workspace.id}/cleanup`);if(!Array.isArray(data.jobs))throw new Error('清理响应缺少计划列表；请检查前后端版本');return data;},retry:false});
  const refresh=()=>{void cache.invalidateQueries({queryKey:key});};
  const create=useMutation({mutationFn:()=>request(`/workspaces/${workspace.id}/cleanup/schedule`,{method:'POST',body:JSON.stringify({enabled:false,dry_run:dryRun})}),onSuccess:refresh});
  const toggle=useMutation({mutationFn:(job:{id:string;enabled:boolean})=>request(`/automation/jobs/${job.id}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:refresh});
  return <div className="memory-record"><h3>Smart Cleanup 计划</h3><p className="hint">复用同一工作空间保护与调度队列；每天检查，1 天闲置、7 天归档、30 天后只回收临时派生地图。默认禁用且只预览；有未交付任务时跳过，不自动删除用户文件。需要显式 tick 或 CLI worker，不另起后台服务。</p>
    <ErrorMessage error={status.error??create.error??toggle.error}/>
    {status.data?.jobs.map(job=><div className="feature-row" key={job.id}><div><strong>{job.enabled?'已启用':'已禁用'}；{job.config.dry_run?'仅预览':'按保护规则维护派生地图'}</strong></div><button className="secondary-button" disabled={toggle.isPending||workspace.status==='recycled'} onClick={()=>toggle.mutate(job)}>{job.enabled?'停用清理计划':'启用清理计划'}</button></div>)}
    {status.data&&!status.data.jobs.length&&<form onSubmit={event=>{event.preventDefault();create.mutate();}}><label>清理方式<select aria-label="清理方式" value={dryRun?'preview':'apply'} onChange={event=>setDryRun(event.target.value==='preview')}><option value="preview">只预览，不改变生命周期或地图</option><option value="apply">明确允许按保护规则维护派生地图</option></select></label><button className="secondary-button" disabled={create.isPending||workspace.status==='recycled'}>创建清理计划（默认禁用）</button></form>}
  </div>;
}

type ObserverJob={id:string;enabled:boolean;interval_seconds:number;config:{max_proposals:number;stale_after_days:number;min_duplicate_bytes:number}};
type ObserverReport={map_status:string;counts:Record<string,number>;proposals:Array<{kind:string;confidence:string;reason:string;action:string;targets:string[]}>;unknown:string[];mode:string;applied:string[];model_calls:number;fingerprint:string}|null;
type ObserverStatus={jobs:ObserverJob[];report:ObserverReport;task_id:string|null;run_id:string|null;applies_changes:boolean};

function ScheduledObserver({workspaceId}:{workspaceId:string}) {
  const cache=useQueryClient();
  const key=['project-observer',workspaceId];
  const status=useQuery({queryKey:key,queryFn:()=>request<ObserverStatus>(`/workspaces/${workspaceId}/observer`),retry:false});
  const create=useMutation({mutationFn:()=>request(`/workspaces/${workspaceId}/observer/schedule`,{method:'POST',body:JSON.stringify({enabled:false})}),onSuccess:()=>void cache.invalidateQueries({queryKey:key})});
  const toggle=useMutation({mutationFn:(job:ObserverJob)=>request(`/automation/jobs/${job.id}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:()=>void cache.invalidateQueries({queryKey:key})});
  const report=status.data?.report;
  return <div className="memory-record" aria-label="项目观察者">
    <h3>减量观察者</h3><p className="hint">按周期读取地图、任务和调度状态，只提出有限的删减建议；不调用模型，不删除源码、成果、任务或日志。报告相同不会重复创建 Task／Run。</p>
    <ErrorMessage error={status.error??create.error??toggle.error}/>
    {status.data?.jobs.map(job=><div className="feature-row" key={job.id}><div><strong>{job.enabled?'已启用':'已禁用'}；每 {job.interval_seconds} 秒</strong><p>最多 {job.config.max_proposals} 条提案，连续失败不会自动修复。</p></div><button className="secondary-button" disabled={toggle.isPending||!workspaceId} onClick={()=>toggle.mutate(job)}>{job.enabled?'停用观察者':'启用观察者'}</button></div>)}
    {status.data&&!status.data.jobs.length&&<form onSubmit={event=>{event.preventDefault();create.mutate();}}><button className="secondary-button" disabled={create.isPending}>创建观察者计划（默认禁用）</button></form>}
    {report&&<div className="observer-report"><p><strong>最近报告：</strong>{report.proposals.length} 条提案；地图 {report.map_status}；模型调用 {report.model_calls}</p>{report.proposals.slice(0,5).map(item=><p key={`${item.kind}/${item.targets.join(',')}`}><strong>{item.kind}</strong>：{item.reason}<br/><span className="hint">建议：{item.action}</span></p>)}{report.unknown.map(item=><p className="hint" key={item}>未判断：{item}</p>)}</div>}
  </div>;
}

type Maintenance={map_present:boolean;generated_at:number|null;freshness:string;execution_gate:boolean;jobs:Array<{id:string;enabled:boolean;interval_seconds:number}>};
export function MapMaintenance({workspaceId,onAutomation}:{workspaceId:string;onAutomation:()=>void}) {
  const cache=useQueryClient();
  const [interval,setInterval]=useState(3600);
  const key=['map-maintenance',workspaceId];
  const status=useQuery({queryKey:key,queryFn:async()=>{const data=await request<Maintenance>(`/workspaces/${workspaceId}/map/maintenance`);if(!Array.isArray(data.jobs))throw new Error('地图维护响应缺少计划列表；请检查前后端版本');return data;},retry:false});
  const refresh=()=>{void cache.invalidateQueries({queryKey:key});void cache.invalidateQueries({queryKey:['automation-jobs',workspaceId]});};
  const create=useMutation({mutationFn:()=>request(`/workspaces/${workspaceId}/map/schedule`,{method:'POST',body:JSON.stringify({interval_seconds:interval,enabled:false})}),onSuccess:refresh});
  const toggle=useMutation({mutationFn:(job:{id:string;enabled:boolean})=>request(`/automation/jobs/${job.id}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:refresh});
  return <section className="run-panel" aria-label="项目地图周期维护"><h3>周期维护</h3>
    <p className="hint">最后扫描：{status.data?.generated_at?formatTime(status.data.generated_at):'尚无记录'}。当前新鲜度{status.data?.freshness==='unknown'?'未知':status.data?.freshness??'未读取'}；没有实时监视，缺失或过时不阻止任务。周期扫描不调用模型，也不声称运行验证。</p>
    <ErrorMessage error={status.error??create.error??toggle.error}/>
    {status.data?.jobs.map(job=><div className="feature-row" key={job.id}><div><strong>每 {job.interval_seconds} 秒增量扫描</strong><p>{job.enabled?'已启用':'已禁用'}；等待同一持久调度队列的 worker／显式 tick。</p></div><button className="secondary-button" disabled={toggle.isPending} onClick={()=>toggle.mutate(job)}>{job.enabled?'停用周期扫描':'启用周期扫描'}</button></div>)}
    {status.data&&!status.data.jobs.length&&<form className="run-controls" onSubmit={event=>{event.preventDefault();create.mutate();}}><label>扫描间隔（秒）<input aria-label="扫描间隔（秒）" type="number" min="1" step="1" required value={interval} onChange={event=>setInterval(Number(event.target.value))}/></label><button className="secondary-button" disabled={create.isPending}>创建周期扫描计划（默认禁用）</button></form>}
    <button className="quiet-button" onClick={onAutomation}>查看自动化队列与显式执行入口</button>
  </section>;
}
