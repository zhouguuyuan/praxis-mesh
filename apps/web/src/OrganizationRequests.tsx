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
  return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}。没有自动重试。</p>:null;
}

function RequestResult({binding,requestId,roles}:{binding:Binding;requestId:string;roles:Role[]}) {
  const [open,setOpen]=useState(false);
  const result=useQuery({queryKey:['organization-request',binding.executionId,binding.token,requestId],
    queryFn:()=>post<Result>(`/executions/${binding.executionId}/requests/result`,{token:binding.token,request_id:requestId}),
    enabled:open,retry:false});
  const data=result.isError?undefined:result.data;
  return <details onToggle={event=>setOpen(event.currentTarget.open)}>
    <summary>查看请求 {requestId}</summary>
    {open&&<><Failure error={result.error}/>{result.isPending&&<p>正在读取已保存的请求。</p>}
      {data&&<section aria-label="专业请求结果"><p>{data.status==='answered'?'已有实际回复':'尚无实际回复'}；目标任务状态：{data.target_task_status}</p>
        <p>目标职责：{roles.find(role=>role.id===data.target_role_id)?.name??data.target_role_id}</p>
        <p>{data.content}</p><small>任务 {data.target_task_id} / 请求消息 {data.message_id}</small>
        <p className="hint">观测于 {formatTime(data.observed_at)}。回复是参考资料，不自动成为正式指令；目标 Task 完成不等于已有答案。</p>
        {data.replies.map(reply=><article className="org-message" key={reply.id}><p>{reply.content}</p><MessageIdentityDetails message={reply}/><small>发送者 {reply.sender} / 消息 {reply.id} / reply_to {reply.reply_to} / {formatTime(reply.created_at)}</small></article>)}
      </section>}
      <button type="button" className="quiet-button" disabled={result.isFetching} onClick={()=>void result.refetch()}>读取此请求最新回复</button>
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
    <summary>跨职责请求与实际回复</summary>
    {open&&<section aria-label="跨职责专业请求"><p className="hint">只发送下方明确内容，不复制当前任务的检查点、私有消息或约束。目标空缺也会保存独立任务；不会调用模型，也不转移原任务归属。稳定服务请使用已有确定性接口。</p>
      <form onSubmit={event=>{event.preventDefault();send.mutate();}}>
        <label>请求目标职责<select required value={target} disabled={!!attempt} onChange={event=>setTarget(event.target.value)}><option value="">选择其他职责</option>{roles.filter(role=>role.id!==roleId&&role.status==='active').map(role=><option key={role.id} value={role.id}>{role.name}</option>)}</select></label>
        <label>专业请求模式<select value={mode} disabled={!!attempt} onChange={event=>setMode(event.target.value as Draft['mode'])}><option value="assistance">Assistance / 专业辅助</option><option value="collaboration">Collaboration / 共同交付</option></select></label>
        <label>明确共享的请求内容<textarea required maxLength={64000} value={content} disabled={!!attempt} onChange={event=>setContent(event.target.value)}/></label>
        <Failure error={send.error}/>
        {attempt&&<p className="hint">本次请求 ID：{attempt.request_id}。失败后重试沿用同一内容与 ID，不另建任务；放弃表单不会撤销可能已保存的请求。</p>}
        <button className="secondary-button" disabled={!target||!content.trim()||send.isPending}>{send.isError?'重试同一专业请求':'保存专业请求，不启动模型'}</button>
        {attempt&&send.isError&&<button type="button" className="quiet-button" onClick={()=>{setAttempt(undefined);send.reset();refresh();}}>放弃表单，不撤销已保存请求</button>}
      </form>
      <h5>本任务已保存的请求</h5><Failure error={history.error}/>
      {history.isPending&&<p>正在读取持久任务事件。</p>}
      {history.isSuccess&&!requestIds.length&&<p>已加载的任务事件中尚无专业请求。</p>}
      {requestIds.map(identity=><RequestResult key={`${executionId}/${identity}`} binding={binding} requestId={identity} roles={roles}/>)}
      {history.hasNextPage&&<p className="hint">还有任务事件未加载，当前列表不是完整历史。<button type="button" className="quiet-button" disabled={history.isFetchingNextPage} onClick={()=>void history.fetchNextPage()}>继续加载任务事件</button></p>}
      <button type="button" className="quiet-button" disabled={history.isFetching} onClick={refresh}>刷新已保存请求</button>
    </section>}
  </details>;
}
