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
  return <section className="run-panel" aria-label="Workspace lifecycle"><h2>Current workspace lifecycle</h2>
    <p className="hint">Cannot idle, archive or reclaim while undelivered tasks exist. Reclaiming removes only rebuildable maps and keeps source files, Git changes, tasks, logs, memory and deliverables.</p>
    <div className="run-controls">{['active','idle','archived'].map(status=><button className="secondary-button" key={status} disabled={change.isPending||workspace.status===status} onClick={()=>change.mutate(status)}>Set to{statusLabel(status)}</button>)}
      <button className="secondary-button" disabled={!eligible||recycle.isPending} onClick={()=>recycle.mutate(true)}>Preview temporary workspace cleanup</button></div>
    <ErrorMessage error={change.error??recycle.error}/>
    {preview&&<div className="memory-record"><p>{preview.action}</p><p>Delete source files:{preview.source_deleted?'Yes':'No'}; delete deliverables:{preview.artifacts_deleted?'Yes':'No'}</p>
      {preview.dry_run?<button className="secondary-button" disabled={!eligible||recycle.isPending} onClick={()=>recycle.mutate(false)}>Confirm reclaiming only this workspace’s derived map</button>:<p>Cleanup performed; history and user files retained.</p>}</div>}
    <ScheduledCleanup workspace={workspace}/>
  </section>;
}

function ScheduledCleanup({workspace}:{workspace:Workspace}) {
  const cache=useQueryClient();
  const [dryRun,setDryRun]=useState(true);
  const key=['workspace-cleanup',workspace.id];
  const status=useQuery({queryKey:key,queryFn:async()=>{const data=await request<{jobs:Array<{id:string;enabled:boolean;config:{dry_run:boolean}}> }>(`/workspaces/${workspace.id}/cleanup`);if(!Array.isArray(data.jobs))throw new Error('Cleanup response lacks schedule list; check frontend and backend versions');return data;},retry:false});
  const refresh=()=>{void cache.invalidateQueries({queryKey:key});};
  const create=useMutation({mutationFn:()=>request(`/workspaces/${workspace.id}/cleanup/schedule`,{method:'POST',body:JSON.stringify({enabled:false,dry_run:dryRun})}),onSuccess:refresh});
  const toggle=useMutation({mutationFn:(job:{id:string;enabled:boolean})=>request(`/automation/jobs/${job.id}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:refresh});
  return <div className="memory-record"><h3>Smart Cleanup schedules</h3><p className="hint">Reuses the same workspace protections and scheduling queue; checks daily: idle after 1 day, archived after 7 days, and only temporary derived maps are reclaimed after 30 days. Disabled and preview-only by default; skipped while undelivered tasks exist, and user files are never deleted automatically. Requires an explicit tick or CLI worker; no separate background service is started.</p>
    <ErrorMessage error={status.error??create.error??toggle.error}/>
    {status.data?.jobs.map(job=><div className="feature-row" key={job.id}><div><strong>{job.enabled?'Enabled':'Disabled'}; {job.config.dry_run?'Preview only':'Maintain derived maps under protection rules'}</strong></div><button className="secondary-button" disabled={toggle.isPending||workspace.status==='recycled'} onClick={()=>toggle.mutate(job)}>{job.enabled?'Disable cleanup schedule':'Enable cleanup schedule'}</button></div>)}
    {status.data&&!status.data.jobs.length&&<form onSubmit={event=>{event.preventDefault();create.mutate();}}><label>Cleanup mode<select aria-label="Cleanup mode" value={dryRun?'preview':'apply'} onChange={event=>setDryRun(event.target.value==='preview')}><option value="preview">Preview only; do not change lifecycle or maps</option><option value="apply">Explicitly allow derived-map maintenance under protection rules</option></select></label><button className="secondary-button" disabled={create.isPending||workspace.status==='recycled'}>Create cleanup schedule (disabled by default)</button></form>}
  </div>;
}

type Maintenance={map_present:boolean;generated_at:number|null;freshness:string;execution_gate:boolean;jobs:Array<{id:string;enabled:boolean;interval_seconds:number}>};
export function MapMaintenance({workspaceId,onAutomation}:{workspaceId:string;onAutomation:()=>void}) {
  const cache=useQueryClient();
  const [interval,setInterval]=useState(3600);
  const key=['map-maintenance',workspaceId];
  const status=useQuery({queryKey:key,queryFn:async()=>{const data=await request<Maintenance>(`/workspaces/${workspaceId}/map/maintenance`);if(!Array.isArray(data.jobs))throw new Error('Map maintenance response lacks schedule list; check frontend and backend versions');return data;},retry:false});
  const refresh=()=>{void cache.invalidateQueries({queryKey:key});void cache.invalidateQueries({queryKey:['automation-jobs',workspaceId]});};
  const create=useMutation({mutationFn:()=>request(`/workspaces/${workspaceId}/map/schedule`,{method:'POST',body:JSON.stringify({interval_seconds:interval,enabled:false})}),onSuccess:refresh});
  const toggle=useMutation({mutationFn:(job:{id:string;enabled:boolean})=>request(`/automation/jobs/${job.id}/state`,{method:'POST',body:JSON.stringify({enabled:!job.enabled})}),onSuccess:refresh});
  return <section className="run-panel" aria-label="Scheduled project map maintenance"><h3>Scheduled maintenance</h3>
    <p className="hint">Last scan:{status.data?.generated_at?formatTime(status.data.generated_at):'No records yet'}. Current freshness{status.data?.freshness==='unknown'?'Unknown':status.data?.freshness??'Not read'}; there is no live monitoring, and missing or stale maps do not block tasks. Periodic scans never call models or claim runtime verification.</p>
    <ErrorMessage error={status.error??create.error??toggle.error}/>
    {status.data?.jobs.map(job=><div className="feature-row" key={job.id}><div><strong>Every {job.interval_seconds} seconds: incremental scan</strong><p>{job.enabled?'Enabled':'Disabled'}; waiting for a worker / explicit tick on the same persistent scheduling queue.</p></div><button className="secondary-button" disabled={toggle.isPending} onClick={()=>toggle.mutate(job)}>{job.enabled?'Disable scheduled scan':'Enable scheduled scan'}</button></div>)}
    {status.data&&!status.data.jobs.length&&<form className="run-controls" onSubmit={event=>{event.preventDefault();create.mutate();}}><label>Scan interval (seconds)<input aria-label="Scan interval (seconds)" type="number" min="1" step="1" required value={interval} onChange={event=>setInterval(Number(event.target.value))}/></label><button className="secondary-button" disabled={create.isPending}>Create scheduled scan (disabled by default)</button></form>}
    <button className="quiet-button" onClick={onAutomation}>View automation queue and explicit execution controls</button>
  </section>;
}
