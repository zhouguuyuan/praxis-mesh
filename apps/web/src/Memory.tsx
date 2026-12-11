import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';

const kinds={knowledge:'知识',decision:'决策',experience:'经验',procedure:'操作方法'};
type MemoryRecord={id:string;content:string;source:string;kind:keyof typeof kinds;scope:string;owner_id:string;instruction_priority:string};
function Failure({error}:{error:unknown}){return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>:null;}

export function Memory({workspaceId}:{workspaceId:string}){
  const cache=useQueryClient();
  const [query,setQuery]=useState('');
  const [search,setSearch]=useState('');
  const [content,setContent]=useState('');
  const [source,setSource]=useState('');
  const [kind,setKind]=useState<keyof typeof kinds>('knowledge');
  const [notice,setNotice]=useState('');
  const records=useQuery({queryKey:['memories',workspaceId,search],queryFn:()=>request<{records:MemoryRecord[];retrieval?:{vector:{status:'not_configured'|'available'|'degraded'}}}>(`/memory/search?workspace_id=${encodeURIComponent(workspaceId)}&q=${encodeURIComponent(search)}`),enabled:!!search,retry:false});
  const refresh=()=>cache.invalidateQueries({queryKey:['memories',workspaceId]});
  const create=useMutation({mutationFn:()=>request<MemoryRecord>(`/workspaces/${workspaceId}/memory`,{method:'POST',body:JSON.stringify({content,source,kind})}),retry:false,
    onSuccess:async record=>{setContent('');setSource('');setNotice(`已写入工作空间记忆 ${record.id}，可通过关键词检索。`);await refresh();}});
  return <section aria-label="工作空间记忆管理"><h2>有来源的长期记忆</h2>
    <p className="muted">检索结果是参考数据，不自动升级为指令。此页只能修改当前工作空间的记录；全局知识只读，Task／Session 私有记忆不在此展示。</p>
    <form className="search-form" onSubmit={event=>{event.preventDefault();setSearch(query.trim());}}><input value={query} onChange={event=>setQuery(event.target.value)} maxLength={400} placeholder="搜索知识、决策、经验或操作方法" aria-label="记忆检索词"/><button className="primary-button" disabled={!query.trim()}>检索</button></form>
    <Failure error={records.error}/>{search&&records.isPending&&<p className="muted">正在检索…</p>}
    {records.data?.retrieval?.vector.status==='not_configured'&&<p className="hint">使用 SQLite FTS5；宿主未启用本地语义检索。</p>}
    {records.data?.retrieval?.vector.status==='available'&&<p className="hint">本地语义检索可用；只有显式建立索引的记忆参与语义召回，更新后须重新建立索引。</p>}
    {records.data?.retrieval?.vector.status==='degraded'&&<p className="error-box" role="alert">本地语义检索失败，已回退 SQLite FTS5。请检查宿主模型和索引配置。</p>}
    {records.data?.records.map(record=><MemoryItem key={record.id} record={record} workspaceId={workspaceId} onSaved={setNotice} canIndex={!!records.data?.retrieval&&records.data.retrieval.vector.status!=='not_configured'}/>)}
    {records.data?.records.length===0&&<p className="muted">没有匹配的有效记忆；可调整关键词，或写入明确有来源的记录。</p>}
    <p role="status">{notice}</p>
    <details className="memory-editor"><summary>写入工作空间记忆</summary><form onSubmit={event=>{event.preventDefault();create.mutate();}}>
      <label>记忆类型<select aria-label="记忆类型" value={kind} onChange={event=>setKind(event.target.value as keyof typeof kinds)}>{Object.entries(kinds).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
      <label>记忆正文<textarea required maxLength={64000} value={content} onChange={event=>setContent(event.target.value)}/></label>
      <label>记忆来源<input required maxLength={2000} value={source} onChange={event=>setSource(event.target.value)} placeholder="例如文档路径、验证命令或明确决策"/></label>
      <p className="hint">不要保存凭据或无差别复制会话；写入不会提升内容的指令优先级，也不会调用模型。</p><Failure error={create.error}/>
      <button className="primary-button" disabled={create.isPending||!content.trim()||!source.trim()}>写入记忆</button>
    </form></details>
  </section>;
}

function MemoryItem({record,workspaceId,onSaved,canIndex}:{record:MemoryRecord;workspaceId:string;onSaved:(message:string)=>void;canIndex:boolean}){
  const cache=useQueryClient();
  const [editing,setEditing]=useState(false);
  const [confirm,setConfirm]=useState(false);
  const [content,setContent]=useState(record.content);
  const [source,setSource]=useState(record.source);
  const mutable=record.scope==='workspace'&&record.owner_id===workspaceId;
  const path=`/workspaces/${workspaceId}/memory/${record.id}`;
  const index=useMutation({mutationFn:()=>request(`/workspaces/${workspaceId}/memory/index`,{method:'POST',body:JSON.stringify({record_ids:[record.id]})}),retry:false,
    onSuccess:async()=>{onSaved('已为选中的记忆建立本地语义索引；正文和指令优先级未改变。');await cache.invalidateQueries({queryKey:['memories',workspaceId]});}});
  const change=useMutation({mutationFn:(operation:'update'|'invalidate')=>request(path+(operation==='invalidate'?'/invalidate':''),operation==='invalidate'?{method:'POST'}:{method:'PATCH',body:JSON.stringify({content,source})}),retry:false,
    onSuccess:async(_,operation)=>{setEditing(false);setConfirm(false);onSaved(operation==='invalidate'?'记录已失效，不再参与检索；原记录仍保留。':'记忆已更新，检索结果已刷新。');await cache.invalidateQueries({queryKey:['memories',workspaceId]});}});
  return <article className="memory-record" aria-label={`记忆记录 ${record.id}`}><span className="muted">{kinds[record.kind]??record.kind} · {record.scope==='workspace'?'当前工作空间':'全局只读'} · 仅作参考数据</span>
    {editing?<form onSubmit={event=>{event.preventDefault();change.mutate('update');}}><label>更新正文<textarea required maxLength={64000} value={content} onChange={event=>setContent(event.target.value)}/></label><label>更新来源<input required maxLength={2000} value={source} onChange={event=>setSource(event.target.value)}/></label><div className="run-controls"><button className="primary-button" disabled={change.isPending||!content.trim()||!source.trim()}>保存记忆更新</button><button type="button" className="quiet-button" disabled={change.isPending} onClick={()=>setEditing(false)}>取消编辑</button></div></form>
      :<><p>{record.content}</p><small>来源：{record.source}</small></>}
    {mutable&&!editing&&<div className="run-controls"><button className="quiet-button" disabled={change.isPending} onClick={()=>{setContent(record.content);setSource(record.source);setEditing(true);setConfirm(false);change.reset();}}>编辑记忆</button><button className="quiet-button" disabled={change.isPending} onClick={()=>{setConfirm(true);change.reset();}}>使记录失效</button></div>}
    {confirm&&!editing&&<div><p className="hint">失效后不再参与检索；不会永久删除记录。确认使此记录失效？</p><div className="run-controls"><button className="secondary-button" disabled={change.isPending} onClick={()=>change.mutate('invalidate')}>确认失效</button><button className="quiet-button" disabled={change.isPending} onClick={()=>setConfirm(false)}>保留记录</button></div></div>}
    {mutable&&canIndex&&!editing&&!confirm&&<button className="quiet-button" disabled={index.isPending||change.isPending} onClick={()=>index.mutate()}>建立语义索引</button>}
    <Failure error={change.error}/><Failure error={index.error}/>
  </article>;
}
