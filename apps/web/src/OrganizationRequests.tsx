import { useState } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';
import { formatTime } from './data';
import { MessageIdentityDetails } from './OrganizationMessageIdentity';
import type { MessageIdentity } from './OrganizationMessageIdentity';

type Role = {id:string;name:string;status:string};
type Binding = {executionId:string;token:number};
type Draft = {request_id:string;target_role_id:string;content:string;mode:'assistance'|'collaboration'};
type TaskEvent = {seq:number;kind:string;payload:Record<string,unknown>};
type Reply = MessageIdentity & {id:string;content:string;sender:string;reply_to:string;created_at:number};
type Result = {request_id:string;target_task_id:string;target_role_id:string;message_id:string;mode:string;content:string;status:string;target_task_status:string;replies:Reply[];observed_at:number;data_only:boolean};

function post<T>(path:string,body:unknown):Promise<T> {
  return request<T>(path,{method:'POST',body:JSON.stringify(body)});
}
function Failure({error}:{error:unknown}) {
  return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}. No automatic retry.</p>:null;
}

function RequestResult({binding,requestId,roles}:{binding:Binding;requestId:string;roles:Role[]}) {
  const [open,setOpen]=useState(false);
  const result=useQuery({queryKey:['organization-request',binding.executionId,binding.token,requestId],
    queryFn:()=>post<Result>(`/executions/${binding.executionId}/requests/result`,{token:binding.token,request_id:requestId}),
    enabled:open,retry:false});
  const data=result.isError?undefined:result.data;
  return <details onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>View request {requestId}</summary>
    {open&&<><Failure error={result.error}/>{result.isPending&&<p>Reading saved request.</p>}
      {data&&<section aria-label="Specialist request result"><p>{data.status==='answered'?'Actual reply available':'No actual reply yet'}; target task status:{data.target_task_status}</p>
        <p>Target responsibility:{roles.find(role=>role.id===data.target_role_id)?.name??data.target_role_id}</p>
        <p>{data.content}</p><small>Tasks {data.target_task_id} / Request message {data.message_id}</small>
        <p className="hint">Observed at {formatTime(data.observed_at)}. Replies are reference material and never become formal directives automatically; completion of the target Task does not mean an answer exists.</p>
        {data.replies.map(reply=><article className="org-message" key={reply.id}><p>{reply.content}</p><MessageIdentityDetails message={reply}/><small>Sender {reply.sender} / Message {reply.id} / reply_to {reply.reply_to} / {formatTime(reply.created_at)}</small></article>)}
      </section>}
      <button type="button" className="quiet-button" disabled={result.isFetching} onClick={()=>void result.refetch()}>Read latest replies to this request</button>
    </>}
  </details>;
}

export function OrganizationRequests({executionId,token,taskId,workspaceId,roleId,roles}:{executionId:string;token:number;taskId:string;workspaceId:string;roleId:string;roles:Role[]}) {
  const cache=useQueryClient();
  const [open,setOpen]=useState(false);
  const [target,setTarget]=useState('');
  const [mode,setMode]=useState<Draft['mode']>('assistance');
  const [content,setContent]=useState('');
  const [attempt,setAttempt]=useState<Draft>();
  const history=useInfiniteQuery({queryKey:['organization-requests',workspaceId,taskId],initialPageParam:0,
    queryFn:({pageParam,signal})=>request<{events:TaskEvent[]}>(`/events?workspace_id=${encodeURIComponent(workspaceId)}&task_id=${encodeURIComponent(taskId)}&after=${pageParam}&limit=1000`,{signal}),
    getNextPageParam:page=>page.events.length===1000?page.events.at(-1)?.seq:undefined,
    enabled:open,retry:false});
  const events=history.data?.pages.flatMap(page=>page.events)??[];
  const requestIds=[...new Set(events.filter(event=>event.kind==='organization.requested')
    .map(event=>event.payload.request_id).filter((identity):identity is string=>typeof identity==='string'))].reverse();
  function refresh() {
    void cache.invalidateQueries({queryKey:['organization-requests',workspaceId,taskId]});
  }
  const send=useMutation({mutationFn:()=>{
    const draft=attempt??{request_id:crypto.randomUUID(),target_role_id:target,content,mode};
    setAttempt(draft);
    return post<Result>(`/executions/${executionId}/requests`,{token,...draft});
  },onSuccess:()=>{
    setAttempt(undefined);setContent('');refresh();
    for(const key of ['organization','role-queue','tasks']) void cache.invalidateQueries({queryKey:[key]});
  }});
  const binding={executionId,token};
  return <details onToggle={event=>{if(event.target===event.currentTarget)setOpen(event.currentTarget.open);}}>
    <summary>Cross-role requests and actual replies</summary>
    {open&&<section aria-label="Cross-role specialist request"><p className="hint">Sends only the explicit content below; the current task’s checkpoints, private messages and constraints are not copied. A separate task is saved even if the target is vacant; no model is called and the original task’s ownership is not transferred. Use existing deterministic interfaces for stable services.</p>
      <form onSubmit={event=>{event.preventDefault();send.mutate();}}>
        <label>Request target responsibility<select required value={target} disabled={!!attempt} onChange={event=>setTarget(event.target.value)}><option value="">Select another responsibility</option>{roles.filter(role=>role.id!==roleId&&role.status==='active').map(role=><option key={role.id} value={role.id}>{role.name}</option>)}</select></label>
        <label>Specialist request mode<select value={mode} disabled={!!attempt} onChange={event=>setMode(event.target.value as Draft['mode'])}><option value="assistance">Assistance / specialist support</option><option value="collaboration">Collaboration / shared delivery</option></select></label>
        <label>Explicitly shared request content<textarea required maxLength={64000} value={content} disabled={!!attempt} onChange={event=>setContent(event.target.value)}/></label>
        <Failure error={send.error}/>
        {attempt&&<p className="hint">This request ID:{attempt.request_id}. Retrying after a failure reuses the same content and ID without creating another task; abandoning the form does not revoke a request that may already be saved.</p>}
        <button className="secondary-button" disabled={!target||!content.trim()||send.isPending}>{send.isError?'Retry the same specialist request':'Save specialist request without starting a model'}</button>
        {attempt&&send.isError&&<button type="button" className="quiet-button" onClick={()=>{setAttempt(undefined);send.reset();refresh();}}>Abandon form without revoking saved request</button>}
      </form>
      <h5>Saved requests for this task</h5><Failure error={history.error}/>
      {history.isPending&&<p>Reading persistent task events.</p>}
      {history.isSuccess&&!requestIds.length&&<p>No specialist requests in the loaded task events yet.</p>}
      {requestIds.map(identity=><RequestResult key={`${executionId}/${identity}`} binding={binding} requestId={identity} roles={roles}/>)}
      {history.hasNextPage&&<p className="hint">More task events remain unloaded; this list is not the full history.<button type="button" className="quiet-button" disabled={history.isFetchingNextPage} onClick={()=>void history.fetchNextPage()}>Load more task events</button></p>}
      <button type="button" className="quiet-button" disabled={history.isFetching} onClick={refresh}>Refresh saved requests</button>
    </section>}
  </details>;
}
