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
  return <section className="org-compose" aria-label="直接联系无任职 Agent"><h4>直接联系顶层 Agent</h4><p className="hint">此组织尚无职责。原始输入和接收 Agent 仍会保存，归属不明确时显式保留待确认；不启动模型或丢弃消息。</p><form onSubmit={event=>{event.preventDefault();send.mutate();}}><label>接收 Agent<select required value={agent} onChange={event=>{setAgent(event.target.value);setRequestId(undefined);}}><option value="">选择顶层 Agent</option>{agents.map(item=><option key={item.id}>{item.id}</option>)}</select></label><label>原始输入<textarea required value={content} onChange={event=>{setContent(event.target.value);setRequestId(undefined);}}/></label><ErrorText error={send.error}/><button className="secondary-button" disabled={!agent||!content.trim()||send.isPending}>持久保存并交给此 Agent</button></form>{receipt&&<p role="status">已保存 {receipt}</p>}</section>;
}

export function AgentModel({agentId,model,runtime,onChange}:{agentId:string;model:string|null;runtime:string;onChange:()=>void}) {
  const [nextModel,setNextModel]=useState(model??'');
  const [nextRuntime,setNextRuntime]=useState(runtime);
  const replace=useMutation({mutationFn:()=>post(`/agents/${agentId}/model`,{model:nextModel,runtime:nextRuntime}),onSuccess:onChange});
  return <details><summary>替换模型或 Runtime</summary><form onSubmit={event=>{event.preventDefault();replace.mutate();}}><p className="hint">保留 Agent、Role 与 Task 的归属；不自动重放工作、不更改模型池，不授予新权限。活跃执行须先妥善结束。</p><label>目标模型<input required value={nextModel} onChange={event=>setNextModel(event.target.value)} maxLength={200}/></label><label>目标 Runtime<input required value={nextRuntime} onChange={event=>setNextRuntime(event.target.value)} maxLength={100}/></label><ErrorText error={replace.error}/><button className="secondary-button" disabled={replace.isPending}>确认替换当前资源</button></form></details>;
}

export function TaskRecovery({taskId,status,roles,onChange}:{taskId:string;status:string;roles:RoleRef[];onChange:()=>void}) {
  const [reason,setReason]=useState('');
  const [target,setTarget]=useState('');
  const operation=useMutation({mutationFn:({action,body}:{action:string;body:unknown})=>post(`/organization-tasks/${taskId}/${action}`,body),onSuccess:onChange});
  return <details><summary>停止、恢复或重新分配此任务</summary><p className="hint">使用同一 Task ID，恢复已有检查点。外部操作或旧进程未知时，后台会拒绝盲目恢复。Done 不会被重新执行。</p><label>操作原因<input value={reason} onChange={event=>setReason(event.target.value)} maxLength={2000}/></label><div className="org-controls"><button className="quiet-button" disabled={!reason.trim()||['done','succeeded','cancelled'].includes(status)||operation.isPending} onClick={()=>operation.mutate({action:'cancel',body:{reason}})}>停止并取消任务</button><button className="quiet-button" disabled={!reason.trim()||!['blocked','failed','interrupted','cancelled'].includes(status)||operation.isPending} onClick={()=>operation.mutate({action:'requeue',body:{reason}})}>显式恢复待办</button></div><label>重新分配目标职责<select value={target} onChange={event=>setTarget(event.target.value)}><option value="">选择职责</option>{roles.filter(role=>role.status==='active').map(role=><option key={role.id} value={role.id}>{role.name}</option>)}</select></label><button className="quiet-button" disabled={!target||operation.isPending} onClick={()=>operation.mutate({action:'reassign',body:{role_id:target}})}>保留任务记录并改派</button><ErrorText error={operation.error}/></details>;
}

export function RoleDefinition({role,onChange}:{role:RoleRef&{responsibilities?:string[];authority?:string[];scope?:string[];interfaces?:string[]};onChange:()=>void}) {
  const [fields,setFields]=useState({responsibilities:(role.responsibilities??[]).join('\n'),authority:(role.authority??[]).join('\n'),scope:(role.scope??[]).join('\n'),interfaces:(role.interfaces??[]).join('\n')});
  const save=useMutation({mutationFn:()=>post(`/roles/${role.id}/definition`,Object.fromEntries(Object.entries(fields).map(([key,value])=>[key,value.split('\n').map(item=>item.trim()).filter(Boolean)]))),onSuccess:onChange});
  const labels:Record<keyof typeof fields,string>={responsibilities:'职责与交付',authority:'决策权限声明',scope:'工作范围',interfaces:'协作接口'};
  return <details><summary>编辑角色的职责、范围与接口</summary><form onSubmit={event=>{event.preventDefault();save.mutate();}}><p className="hint">这些是组织职责声明，不会改变原生工具权限或 OS 沙箱。</p>{Object.entries(labels).map(([key,label])=><label key={key}>{label}（每行一项）<textarea value={fields[key as keyof typeof fields]} onChange={event=>setFields(current=>({...current,[key]:event.target.value}))}/></label>)}<ErrorText error={save.error}/><button className="secondary-button" disabled={save.isPending}>保存角色定义</button></form></details>;
}
