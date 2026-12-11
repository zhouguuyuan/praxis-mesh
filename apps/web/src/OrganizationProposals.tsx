import { useState } from 'react';
import { useMutation, useQuery } from '@tanstack/react-query';
import { request } from './api';

type Proposal=Record<string,unknown>&{name:string;purpose:string;responsibilities:string[];scope:string[];evidence:string};
type Preview={status:string;proposals:Proposal[];needs_human_confirmation:boolean};

export function OrganizationLinks({workspaceId,onChange}:{workspaceId?:string;onChange:()=>void}) {
  const [open,setOpen]=useState(false);
  const [organizationId,setOrganizationId]=useState('');
  const organizations=useQuery({queryKey:['all-organizations-for-link'],queryFn:()=>request<{organizations:Array<{id:string;name:string}>}>('/organizations'),enabled:open,retry:false});
  const link=useMutation({mutationFn:()=>request(`/organizations/${organizationId}/workspaces`,{method:'POST',body:JSON.stringify({workspace_id:workspaceId})}),onSuccess:onChange});
  if(!workspaceId)return null;
  return <details onToggle={event=>setOpen(event.currentTarget.open)}><summary>将已有组织连接到当前工作空间</summary><p className="hint">连接组织与工作环境，不复制源码或状态，也不将 Workspace 变成 Organization。</p><select aria-label="选择要连接的已有组织" value={organizationId} onChange={event=>setOrganizationId(event.target.value)}><option value="">选择组织</option>{organizations.data?.organizations.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select><button className="secondary-button" disabled={!organizationId||link.isPending} onClick={()=>link.mutate()}>连接当前工作空间</button>{(link.error||organizations.error)&&<p className="error-box" role="alert">{String(link.error??organizations.error)}</p>}</details>;
}

export function OrganizationProposals({organizationId,workspaceId,onChange}:{organizationId:string;workspaceId?:string;onChange:()=>void}) {
  const [confirmed,setConfirmed]=useState(false);
  const preview=useQuery({queryKey:['organization-role-proposals',organizationId,workspaceId],queryFn:()=>request<Preview>(`/organizations/${organizationId}/role-proposals?workspace_id=${encodeURIComponent(workspaceId!)}`),enabled:false,retry:false});
  const apply=useMutation({mutationFn:()=>request(`/organizations/${organizationId}/role-proposals/apply`,{method:'POST',body:JSON.stringify({workspace_id:workspaceId,proposals:preview.data!.proposals,confirmed})}),onSuccess:()=>{setConfirmed(false);onChange();}});
  const error=preview.error??apply.error;
  return <details className="org-role-proposals"><summary>从项目价值流预览职责建议</summary><p className="hint">Project Map 描述项目，Organization Map 描述职责；角色不机械对应目录。这里只读取已经保存的项目认知，不调用模型、不自动建立或重组组织。</p><button className="secondary-button" disabled={!workspaceId||preview.isFetching} onClick={()=>{setConfirmed(false);void preview.refetch();}}>预览当前项目的角色建议</button>{error&&<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>}{preview.data&&<><p>{preview.data.status==='unknown'?'缺少可验证语义区划，仅提供待确认的通用职责候选。':'以下候选来自持久项目语义区划，仍需人类确认。'}</p>{preview.data.proposals.map((proposal,index)=><article className="org-message" key={index}><h4>{proposal.name}</h4><p>{proposal.purpose}</p><ul>{proposal.responsibilities.map(item=><li key={item}>{item}</li>)}</ul><small>依据：{proposal.evidence}；关联范围：{proposal.scope.join('、')||'尚未明确'}</small></article>)}<label className="org-confirm"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>我已核对这些职责建议，明确建立上述角色；不把模型推断视为事实</label><button className="secondary-button" disabled={!confirmed||!preview.data.proposals.length||apply.isPending} onClick={()=>apply.mutate()}>确认建立建议角色</button></>}{apply.isSuccess&&<p role="status">已按确认的职责建议建立角色，未自动授予任职或执行任务。</p>}</details>;
}
