import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { ProjectMap, RuntimeInfo } from './data';
import { statusLabel } from './data';
import { request } from './api';

export function SemanticAnalysis({workspaceId,runtimes,onTasks}:{workspaceId:string;runtimes:RuntimeInfo[];onTasks:()=>void}) {
  const cache=useQueryClient();
  const [subRuntime,setSubRuntime]=useState('');
  const [superRuntime,setSuperRuntime]=useState('');
  const [subModel,setSubModel]=useState('');
  const [superModel,setSuperModel]=useState('');
  const [calls,setCalls]=useState(2);
  const [timeout,setTimeout]=useState(60);
  const [access,setAccess]=useState('read-only');
  const [refresh,setRefresh]=useState(false);
  const [confirmed,setConfirmed]=useState(false);
  const recommended=runtimes.find(runtime=>runtime.available&&runtime.capabilities?.read_only===true)?.id??'';
  useEffect(()=>{if(recommended){setSubRuntime(value=>value||recommended);setSuperRuntime(value=>value||recommended);}},[recommended]);
  const analysis=useMutation({retry:false,mutationFn:()=>request<ProjectMap>(`/workspaces/${workspaceId}/map/understand`,{
    method:'POST',body:JSON.stringify({sub_runtime:subRuntime,super_runtime:superRuntime,
      ...(subModel?{sub_model:subModel}:{}),...(superModel?{super_model:superModel}:{}),
      max_sub_calls:calls,timeout,access,refresh,execute:confirmed})}),
    onSuccess:data=>{cache.setQueryData(['map',workspaceId],data);void cache.invalidateQueries({queryKey:['map-maintenance',workspaceId]});},
    onError:()=>{void cache.invalidateQueries({queryKey:['map',workspaceId]});},
    onSettled:()=>{setConfirmed(false);void cache.invalidateQueries({queryKey:['tasks',workspaceId]});}});
  const selected=[subRuntime,superRuntime].map(name=>runtimes.find(runtime=>runtime.id===name));
  const available=selected.every(runtime=>runtime?.available===true);
  const readonlyAvailable=access!=='read-only'||selected.every(runtime=>runtime?.capabilities?.read_only===true);
  const result=analysis.data?.semantic.analysis;
  const options=runtimes.map(runtime=><option key={runtime.id} value={runtime.id} disabled={!runtime.available}>{runtime.id}{!runtime.available?' (not ready)':''}</option>);
  return <section className="run-panel semantic-analysis" aria-label="Headless project semantic analysis"><h3>AI deep analysis (optional)</h3>
    <p className="hint">Run this when you need module responsibilities and collaboration explained. By default it uses an installed runtime that supports read-only mode, with its native model configuration; at most {calls} local analyses and 1 global synthesis; no automatic retries or permission expansion.</p>
    <p>Sub: {subRuntime||'No read-only runtime found yet'}; Super: {superRuntime||'No read-only runtime found yet'}. </p>
    <form onSubmit={event=>{event.preventDefault();if(confirmed&&available&&readonlyAvailable)analysis.mutate();}}>
      <fieldset disabled={analysis.isPending} className="semantic-form">
        <details><summary>Configure this headless analysis</summary><div className="semantic-fields">
          <label>Sub Runtime<select aria-label="Sub Runtime" required value={subRuntime} onChange={event=>{setSubRuntime(event.target.value);setConfirmed(false);}}><option value="">Select local analysis Runtime</option>{options}</select></label>
          <label>Sub model (optional)<input value={subModel} onChange={event=>{setSubModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="Keep native configuration"/></label>
          <label>Super Runtime<select aria-label="Super Runtime" required value={superRuntime} onChange={event=>{setSuperRuntime(event.target.value);setConfirmed(false);}}><option value="">Select global synthesis Runtime</option>{options}</select></label>
          <label>Super model (optional)<input value={superModel} onChange={event=>{setSuperModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="Keep native configuration"/></label>
          <label>Maximum Sub calls<input type="number" min="1" max="8" step="1" required value={calls} onChange={event=>{setCalls(Number(event.target.value));setConfirmed(false);}}/></label>
          <label>Timeout per call (seconds)<input type="number" min="1" max="300" required value={timeout} onChange={event=>{setTimeout(Number(event.target.value));setConfirmed(false);}}/></label>
          <label>Native access mode<select aria-label="Semantic analysis access mode" value={access} onChange={event=>{setAccess(event.target.value);setConfirmed(false);}}><option value="read-only">Native read-only</option><option value="read-write">Explicitly retain native write permissions and approvals</option></select></label>
          <label className="permission-choice"><input type="checkbox" checked={refresh} onChange={event=>{setRefresh(event.target.checked);setConfirmed(false);}}/>Analyze again without reusing valid cache</label>
        </div></details>
        {!readonlyAvailable&&available&&<p className="notice">The selected runtime does not support native read-only mode; choose another in the advanced configuration. Permissions are never expanded automatically.</p>}
        {!available&&<p className="notice">No usable runtime found yet. Connect a local runtime on the Agents page, or choose one in the advanced configuration.</p>}
        <label className="permission-choice"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>I confirm handing the analysis context to the selected Runtime, which may send it to its external service and use quota</label>
        <button className="primary-button" disabled={!confirmed||!available||!readonlyAvailable||analysis.isPending}>{analysis.isPending?'Analyzing in depth…':'Start AI deep analysis'}</button>
      </fieldset>
    </form>
    {analysis.isPending&&<p role="status" className="notice">Running. Closing the page does not cancel it; view or cancel the actual execution on the Tasks page.</p>}
    {analysis.error&&<p role="alert" className="inline-error">{analysis.error instanceof Error?analysis.error.message:String(analysis.error)}; no automatic retry; execution records retained.</p>}
    {result&&<div className="memory-record"><p>This analysis status:{statusLabel(result.status)}. View results under Semantic regions above.</p><details><summary>View analysis sources and execution records</summary><p>AI analysis has not been verified by running the project.</p>{result.errors?.map((error,index)=><p className="notice" key={index}>{error.tier}: {statusLabel(error.status)}; {JSON.stringify(error.error??{})}</p>)}{result.runtime_runs?.map((run,index)=><p key={`${run.run_id??run.task_id}/${index}`}><strong>{run.tier}</strong> / {run.runtime} / {statusLabel(run.status)}{run.cache_reused?' (reuse historical records without another call)':''}<br/>Task: {run.task_id}; Run: {run.run_id??'No execution receipt obtained yet'}<br/>Requested model:{run.requested_model??'Native configuration'}; actual model:{typeof run.served_model==='string'?run.served_model:'Not reported'}</p>)}</details></div>}
    <button className="quiet-button" onClick={onTasks}>View analysis task and actual Run</button>
  </section>;
}
