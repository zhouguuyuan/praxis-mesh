import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';
import type { RuntimeInfo } from './data';

interface Job {id:string;enabled:boolean;trigger_kind:string;interval_seconds:number|null;config:{goal:string}}
interface Trigger {id:string;state:string;task_id:string|null;run_id:string|null;error:{message:string}|null}

export function Automation({workspaceId,runtimes}:{workspaceId?:string;runtimes:RuntimeInfo[]}) {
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
  const tick=useMutation({mutationFn:()=>request<{triggers:Trigger[]}>('/automation/tick?limit=1',{method:'POST'}),onSuccess:changed});
  const error=jobs.error??records.error??create.error??state.error??manual.error??tick.error;
  return <section>
    <h2>Explicit triggers and scheduling</h2><p className="muted">Schedules are persisted and disabled by default. There is currently no background daemon; neither enabling nor queuing runs anything automatically, so tick must be run explicitly.</p>
    {error&&<p className="error-box" role="alert">{String(error instanceof Error?error.message:error)}</p>}
    <form onSubmit={event=>{event.preventDefault();create.mutate();}}>
      <label>Automation task goal<textarea required value={goal} onChange={event=>setGoal(event.target.value)}/></label>
      <label>Automation acceptance criteria (one per line)<textarea required value={acceptance} onChange={event=>setAcceptance(event.target.value)}/></label>
      <label>Execution Runtime<select required value={runtime} onChange={event=>setRuntime(event.target.value)}><option value="">Select a local Runtime</option>{runtimes.map(row=><option key={row.id} value={row.id} disabled={!row.available}>{row.id}</option>)}</select></label>
      <label>Trigger<select value={trigger} onChange={event=>setTrigger(event.target.value)}><option value="manual">Queue manually</option><option value="interval">Interval due (consumed by tick)</option></select></label>
      {trigger==='interval'&&<label>Interval in seconds<input required type="number" min="1" value={interval} onChange={event=>setInterval(Number(event.target.value))}/></label>}
      <button className="primary-button" disabled={!workspaceId||create.isPending||!runtime}>Save as disabled schedule</button>
    </form>
    {jobs.data?.jobs.map(job=><article key={job.id} className="feature-row"><div><h3>{job.config.goal}</h3><p>{job.id}</p><p>{job.enabled?'Enabled':'Disabled'} / {job.trigger_kind}{job.interval_seconds?` / ${job.interval_seconds} seconds`:''}</p><button className="quiet-button" onClick={()=>setSelected(job.id)}>View trigger records</button></div><div>
      <button className="quiet-button" disabled={state.isPending} onClick={()=>state.mutate(job)}>{job.enabled?'Disable':'Enable'}</button>
      {job.trigger_kind==='manual'&&<button className="quiet-button" disabled={!job.enabled||manual.isPending} onClick={()=>{setSelected(job.id);manual.mutate(job.id);}}>Queue once</button>}
    </div></article>)}
    <h3>Consume queue</h3><p className="hint">This consumes at most one due / queued task across all workspaces and may start a real model and use its quota. It never retries automatically, upgrades models or obtains business authorization.</p>
    <button className="secondary-button" disabled={tick.isPending} onClick={()=>tick.mutate()}>Explicitly run one global tick</button>
    {tick.data?.triggers.length===0&&<p className="notice">No consumable triggers this time.</p>}
    {selected&&<><h3>Actual triggers for the selected schedule</h3><p className="hint">dispatched means only that it was handed to an actual Task / Run, not that the goal is complete.</p>{records.data?.triggers.map(row=><article key={row.id} className="memory-record"><strong>{row.state}</strong><p>{row.error?.message??(row.task_id?`Task ${row.task_id} / Run ${row.run_id}`:'No Task / Run result yet')}</p></article>)}</>}
  </section>;
}
