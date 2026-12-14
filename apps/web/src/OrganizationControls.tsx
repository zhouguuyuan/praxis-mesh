import { useState } from 'react';
import { useMutation } from '@tanstack/react-query';
import { request } from './api';
import type { RoleRef } from './OrganizationTools';

function post(path:string,body:unknown) {return request(path,{method:'POST',body:JSON.stringify(body)});}
function ErrorText({error}:{error:unknown}) {return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>:null;}

export function DirectAgentContact({organizationId,agents,workspaceId,onChange}:{organizationId:string;agents:Array<{id:string}>;workspaceId?:string;onChange:()=>void}) {
  const [agent,setAgent]=useState('');
  const [content,setContent]=useState('');
  const [requestId,setRequestId]=useState<string>();
  const [receipt,setReceipt]=useState('');
  const send=useMutation({mutationFn:()=>{const id=requestId??crypto.randomUUID();setRequestId(id);return request<{id:string;status:string}>(`/organizations/${organizationId}/interact`,{method:'POST',body:JSON.stringify({received_by:agent,content,request_id:id,source:'workbench',workspace_id:workspaceId??null})});},onSuccess:result=>{setReceipt(`${result.id} / ${result.status}`);setContent('');setRequestId(undefined);onChange();}});
  if(!agents.length)return null;
  return <section className="org-compose" aria-label="Contact unassigned Agent directly"><h4>Contact top-level Agent directly</h4><p className="hint">This organization has no responsibilities yet. The original input and receiving Agent are still saved and explicitly kept for confirmation when ownership is unclear; no model is started and no message is discarded.</p><form onSubmit={event=>{event.preventDefault();send.mutate();}}><label>Receiving Agent<select required value={agent} onChange={event=>{setAgent(event.target.value);setRequestId(undefined);}}><option value="">Select top-level Agent</option>{agents.map(item=><option key={item.id}>{item.id}</option>)}</select></label><label>Original input<textarea required value={content} onChange={event=>{setContent(event.target.value);setRequestId(undefined);}}/></label><ErrorText error={send.error}/><button className="secondary-button" disabled={!agent||!content.trim()||send.isPending}>Persist and send to this Agent</button></form>{receipt&&<p role="status">Saved {receipt}</p>}</section>;
}

export function AgentModel({agentId,model,runtime,onChange}:{agentId:string;model:string|null;runtime:string;onChange:()=>void}) {
  const [nextModel,setNextModel]=useState(model??'');
  const [nextRuntime,setNextRuntime]=useState(runtime);
  const replace=useMutation({mutationFn:()=>post(`/agents/${agentId}/model`,{model:nextModel,runtime:nextRuntime}),onSuccess:onChange});
  return <details><summary>Replace model or Runtime</summary><form onSubmit={event=>{event.preventDefault();replace.mutate();}}><p className="hint">Keeps Agent, Role and Task ownership; does not replay work automatically, change model pools or grant new permissions. Active executions must be finished properly first.</p><label>Target model<input required value={nextModel} onChange={event=>setNextModel(event.target.value)} maxLength={200}/></label><label>Target Runtime<input required value={nextRuntime} onChange={event=>setNextRuntime(event.target.value)} maxLength={100}/></label><ErrorText error={replace.error}/><button className="secondary-button" disabled={replace.isPending}>Confirm replacement of current resources</button></form></details>;
}

export function TaskRecovery({taskId,status,roles,onChange}:{taskId:string;status:string;roles:RoleRef[];onChange:()=>void}) {
  const [reason,setReason]=useState('');
  const [target,setTarget]=useState('');
  const operation=useMutation({mutationFn:({action,body}:{action:string;body:unknown})=>post(`/organization-tasks/${taskId}/${action}`,body),onSuccess:onChange});
  return <details><summary>Stop, recover or reassign this task</summary><p className="hint">Uses the same Task ID and resumes from the existing checkpoint. When external actions or the old process are unknown, the backend refuses a blind recovery. Done tasks are never re-executed.</p><label>Reason for operation<input value={reason} onChange={event=>setReason(event.target.value)} maxLength={2000}/></label><div className="org-controls"><button className="quiet-button" disabled={!reason.trim()||['done','succeeded','cancelled'].includes(status)||operation.isPending} onClick={()=>operation.mutate({action:'cancel',body:{reason}})}>Stop and cancel task</button><button className="quiet-button" disabled={!reason.trim()||!['blocked','failed','interrupted','cancelled'].includes(status)||operation.isPending} onClick={()=>operation.mutate({action:'requeue',body:{reason}})}>Explicitly restore to-do</button></div><label>Reassignment target responsibility<select value={target} onChange={event=>setTarget(event.target.value)}><option value="">Select responsibility</option>{roles.filter(role=>role.status==='active').map(role=><option key={role.id} value={role.id}>{role.name}</option>)}</select></label><button className="quiet-button" disabled={!target||operation.isPending} onClick={()=>operation.mutate({action:'reassign',body:{role_id:target}})}>Keep task record and reassign</button><ErrorText error={operation.error}/></details>;
}

export function RoleDefinition({role,onChange}:{role:RoleRef&{responsibilities?:string[];authority?:string[];scope?:string[];interfaces?:string[]};onChange:()=>void}) {
  const [fields,setFields]=useState({responsibilities:(role.responsibilities??[]).join('\n'),authority:(role.authority??[]).join('\n'),scope:(role.scope??[]).join('\n'),interfaces:(role.interfaces??[]).join('\n')});
  const save=useMutation({mutationFn:()=>post(`/roles/${role.id}/definition`,Object.fromEntries(Object.entries(fields).map(([key,value])=>[key,value.split('\n').map(item=>item.trim()).filter(Boolean)]))),onSuccess:onChange});
  const labels:Record<keyof typeof fields,string>={responsibilities:'Responsibilities and deliverables',authority:'Decision authority declaration',scope:'Work scope',interfaces:'Collaboration interfaces'};
  return <details><summary>Edit role responsibilities, scope and interfaces</summary><form onSubmit={event=>{event.preventDefault();save.mutate();}}><p className="hint">These are organization responsibility declarations; they do not change native tool permissions or the OS sandbox.</p>{Object.entries(labels).map(([key,label])=><label key={key}>{label} (one per line)<textarea value={fields[key as keyof typeof fields]} onChange={event=>setFields(current=>({...current,[key]:event.target.value}))}/></label>)}<ErrorText error={save.error}/><button className="secondary-button" disabled={save.isPending}>Save role definition</button></form></details>;
}
