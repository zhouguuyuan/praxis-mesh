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
  return <details onToggle={event=>setOpen(event.currentTarget.open)}><summary>Connect an existing organization to this workspace</summary><p className="hint">connects the organization and the working environment without copying source or state, and does not turn a Workspace into an Organization.</p><select aria-label="Select an existing organization to connect" value={organizationId} onChange={event=>setOrganizationId(event.target.value)}><option value="">Select organization</option>{organizations.data?.organizations.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select><button className="secondary-button" disabled={!organizationId||link.isPending} onClick={()=>link.mutate()}>Connect current workspace</button>{(link.error||organizations.error)&&<p className="error-box" role="alert">{String(link.error??organizations.error)}</p>}</details>;
}

export function OrganizationProposals({organizationId,workspaceId,onChange}:{organizationId:string;workspaceId?:string;onChange:()=>void}) {
  const [confirmed,setConfirmed]=useState(false);
  const preview=useQuery({queryKey:['organization-role-proposals',organizationId,workspaceId],queryFn:()=>request<Preview>(`/organizations/${organizationId}/role-proposals?workspace_id=${encodeURIComponent(workspaceId!)}`),enabled:false,retry:false});
  const apply=useMutation({mutationFn:()=>request(`/organizations/${organizationId}/role-proposals/apply`,{method:'POST',body:JSON.stringify({workspace_id:workspaceId,proposals:preview.data!.proposals,confirmed})}),onSuccess:()=>{setConfirmed(false);onChange();}});
  const error=preview.error??apply.error;
  return <details className="org-role-proposals"><summary>Preview responsibilities from project value streams</summary><p className="hint">Project Map describes the project and the Organization Map describes responsibilities; roles do not map mechanically to directories. This only reads saved project intelligence; it does not call models or create or restructure organizations automatically.</p><button className="secondary-button" disabled={!workspaceId||preview.isFetching} onClick={()=>{setConfirmed(false);void preview.refetch();}}>Preview role suggestions for this project</button>{error&&<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>}{preview.data&&<><p>{preview.data.status==='unknown'?'No verifiable semantic regions; only generic responsibility candidates awaiting confirmation are offered.':'These candidates come from persisted project semantic regions and still require human confirmation.'}</p>{preview.data.proposals.map((proposal,index)=><article className="org-message" key={index}><h4>{proposal.name}</h4><p>{proposal.purpose}</p><ul>{proposal.responsibilities.map(item=><li key={item}>{item}</li>)}</ul><small>Evidence:{proposal.evidence}; related scope:{proposal.scope.join(', ')||'Unspecified'}</small></article>)}<label className="org-confirm"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>I have reviewed these responsibility suggestions and explicitly create the roles above; model inferences are not treated as facts</label><button className="secondary-button" disabled={!confirmed||!preview.data.proposals.length||apply.isPending} onClick={()=>apply.mutate()}>Confirm creation of suggested roles</button></>}{apply.isSuccess&&<p role="status">Roles were created from the confirmed responsibility suggestions; no assignments were granted and no tasks were executed automatically.</p>}</details>;
}
