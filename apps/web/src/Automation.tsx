import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type { PickTask } from './Desk';
import { RunLink } from './Desk';
import { request } from './api';
import { runtimeLabel, type RuntimeInfo } from './data';

interface Job {id:string;enabled:boolean;trigger_kind:string;interval_seconds:number|null;config:{goal:string}}
interface Trigger {id:string;state:string;task_id:string|null;run_id:string|null;error:{message:string}|null}

export function Automation({workspaceId,runtimes,pick}:{workspaceId?:string;runtimes:RuntimeInfo[];pick:PickTask}) {
  const cache=useQueryClient();
  const [goal,setGoal]=useState('');
  const [acceptance,setAcceptance]=useState('');
  const [runtime,setRuntime]=useState('');
  const [trigger,setTrigger]=useState('manual');
  const [interval,setInterval]=useState(3600);
  const [selected,setSelected]=useState('');
  const jobs=useQuery({queryKey:['automation',workspaceId],enabled:!!workspaceId,
    queryFn:()=>request<{jobs:Job[]}>(`/automation/jobs?workspace_id=${encodeURIComponent(workspaceId!)}`)});
  const records=useQuery({queryKey:['automation-triggers',selected],enabled:!!selected,
    queryFn:()=>request<{triggers:Trigger[]}>(`/automation/jobs/${encodeURIComponent(selected)}/triggers`)});
  const changed=()=>{void cache.invalidateQueries({queryKey:['automation']});void cache.invalidateQueries({queryKey:['automation-triggers']});};
  const create=useMutation({mutationFn:()=>request<Job>('/automation/jobs',{method:'POST',body:JSON.stringify({
    id:crypto.randomUUID(),task:{workspace_id:workspaceId,goal,acceptance:acceptance.split('\n').map(value=>value.trim()).filter(Boolean)},
    run:{runtime},trigger,...(trigger==='interval'?{interval_seconds:interval}:{})})}),onSuccess:job=>{setSelected(job.id);changed();}});
  const state=useMutation({mutationFn:(job:Job)=>request(`/automation/jobs/${encodeURIComponent(job.id)}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:changed});
  const manual=useMutation({mutationFn:(id:string)=>request(`/automation/jobs/${encodeURIComponent(id)}/manual`,{method:'POST',body:JSON.stringify({request_id:crypto.randomUUID()})}),onSuccess:changed});
  const tick=useMutation({mutationFn:()=>request<{triggers:Trigger[]}>('/automation/tick?limit=1',{method:'POST'}),onSuccess:()=>{
    changed();
    // tick 可能消费其他工作空间的计划；只刷新查询，不代替用户切换目标。
    void cache.invalidateQueries({queryKey:['tasks']});
    void cache.invalidateQueries({queryKey:['recent-runs']});
  }});
  const error=jobs.error??records.error??create.error??state.error??manual.error??tick.error;
  return <section>
    <h2>显式触发与调度</h2><p className="muted">计划持久保存，默认禁用。当前没有后台守护进程；启用和排队均不会自动执行，必须显式运行 tick。</p>
    {error&&<p className="error-box" role="alert">{String(error instanceof Error?error.message:error)}</p>}
    <form onSubmit={event=>{event.preventDefault();create.mutate();}}>
      <label>自动化任务目标<textarea required value={goal} onChange={event=>setGoal(event.target.value)}/></label>
      <label>自动化验收条件（每行一项）<textarea required value={acceptance} onChange={event=>setAcceptance(event.target.value)}/></label>
      <label>执行 Runtime<select required value={runtime} onChange={event=>setRuntime(event.target.value)}><option value="">选择本机 Runtime</option>{runtimes.map(row=><option key={row.id} value={row.id} disabled={!row.available}>{runtimeLabel(row.id)}</option>)}</select></label>
      <label>触发方式<select value={trigger} onChange={event=>setTrigger(event.target.value)}><option value="manual">手动排队</option><option value="interval">间隔到期（由 tick 消费）</option></select></label>
      {trigger==='interval'&&<label>间隔秒数<input required type="number" min="1" value={interval} onChange={event=>setInterval(Number(event.target.value))}/></label>}
      <button className="primary-button" disabled={!workspaceId||create.isPending||!runtime}>保存为禁用计划</button>
    </form>
    {jobs.data?.jobs.map(job=><article key={job.id} className="feature-row"><div><h3>{job.config.goal}</h3><p>{job.id}</p><p>{job.enabled?'已启用':'已禁用'} / {job.trigger_kind}{job.interval_seconds?` / ${job.interval_seconds} 秒`:''}</p><button className="quiet-button" onClick={()=>setSelected(job.id)}>查看触发记录</button></div><div>
      <button className="quiet-button" disabled={state.isPending} onClick={()=>state.mutate(job)}>{job.enabled?'禁用':'启用'}</button>
      {job.trigger_kind==='manual'&&<button className="quiet-button" disabled={!job.enabled||manual.isPending} onClick={()=>{setSelected(job.id);manual.mutate(job.id);}}>排队一次</button>}
    </div></article>)}
    <h3>消费队列</h3><p className="hint">此操作在全部工作空间中消费最多一个到期／排队任务，可能启动真实模型并消耗其额度。不会自动重试、升级模型或取得业务授权。</p>
    <button className="secondary-button" disabled={tick.isPending} onClick={()=>tick.mutate()}>显式执行一次全局 tick</button>
    {tick.data?.triggers.length===0&&<p className="notice">本次没有可消费的触发。</p>}
    {selected&&<><h3>所选计划的实际触发</h3><p className="hint">dispatched 仅代表已交给实际 Task／Run，不代表目标完成。</p>{records.data?.triggers.map(row=><article key={row.id} className="memory-record"><strong>{row.state}</strong><p>{row.error?.message??(row.task_id?`Task ${row.task_id} / Run ${row.run_id??'尚未取得执行收据'}`:'尚无 Task／Run 结果')}</p>
      {row.task_id&&<RunLink taskId={row.task_id} runId={row.run_id} pick={pick}/>}
    </article>)}</>}
  </section>;
}
