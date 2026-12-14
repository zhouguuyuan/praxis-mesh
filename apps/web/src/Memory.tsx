import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';

const kinds={knowledge:'Knowledge',decision:'Decision',experience:'Experience',procedure:'Procedure'};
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
    onSuccess:async record=>{setContent('');setSource('');setNotice(`Saved workspace memory ${record.id}; available through keyword search.`);await refresh();}});
  return <section aria-label="Workspace memory management"><h2>Long-term memory with sources</h2>
    <p className="muted">Search results are reference data and are never promoted to instructions automatically. This page can change only records of the current workspace; global knowledge is read-only, and Task / Session private memory is not shown here.</p>
    <form className="search-form" onSubmit={event=>{event.preventDefault();setSearch(query.trim());}}><input value={query} onChange={event=>setQuery(event.target.value)} maxLength={400} placeholder="Search knowledge, decisions, experience or procedures" aria-label="Memory search query"/><button className="primary-button" disabled={!query.trim()}>Search</button></form>
    <Failure error={records.error}/>{search&&records.isPending&&<p className="muted">Searching…</p>}
    {records.data?.retrieval?.vector.status==='not_configured'&&<p className="hint">Using SQLite FTS5; the host has not enabled local semantic search.</p>}
    {records.data?.retrieval?.vector.status==='available'&&<p className="hint">Local semantic search is available; only explicitly indexed memories take part in semantic recall, and they must be re-indexed after updates.</p>}
    {records.data?.retrieval?.vector.status==='degraded'&&<p className="error-box" role="alert">Local semantic search failed; fell back to SQLite FTS5. Check the host model and index configuration.</p>}
    {records.data?.records.map(record=><MemoryItem key={record.id} record={record} workspaceId={workspaceId} onSaved={setNotice} canIndex={!!records.data?.retrieval&&records.data.retrieval.vector.status!=='not_configured'}/>)}
    {records.data?.records.length===0&&<p className="muted">No matching active memory; adjust the keywords or write a record with an explicit source.</p>}
    <p role="status">{notice}</p>
    <details className="memory-editor"><summary>Write workspace memory</summary><form onSubmit={event=>{event.preventDefault();create.mutate();}}>
      <label>Memory type<select aria-label="Memory type" value={kind} onChange={event=>setKind(event.target.value as keyof typeof kinds)}>{Object.entries(kinds).map(([value,label])=><option key={value} value={value}>{label}</option>)}</select></label>
      <label>Memory content<textarea required maxLength={64000} value={content} onChange={event=>setContent(event.target.value)}/></label>
      <label>Memory source<input required maxLength={2000} value={source} onChange={event=>setSource(event.target.value)} placeholder="For example: a document path, verification command or explicit decision"/></label>
      <p className="hint">Do not store credentials or copy sessions indiscriminately; writing does not raise the content’s instruction priority and never calls a model.</p><Failure error={create.error}/>
      <button className="primary-button" disabled={create.isPending||!content.trim()||!source.trim()}>Write memory</button>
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
    onSuccess:async()=>{onSaved('Built a local semantic index for the selected memories; content and instruction priority are unchanged.');await cache.invalidateQueries({queryKey:['memories',workspaceId]});}});
  const change=useMutation({mutationFn:(operation:'update'|'invalidate')=>request(path+(operation==='invalidate'?'/invalidate':''),operation==='invalidate'?{method:'POST'}:{method:'PATCH',body:JSON.stringify({content,source})}),retry:false,
    onSuccess:async(_,operation)=>{setEditing(false);setConfirm(false);onSaved(operation==='invalidate'?'Record invalidated and excluded from search; the original record is retained.':'Memory updated; search results refreshed.');await cache.invalidateQueries({queryKey:['memories',workspaceId]});}});
  return <article className="memory-record" aria-label={`Memory record ${record.id}`}><span className="muted">{kinds[record.kind]??record.kind} · {record.scope==='workspace'?'Current workspace':'Global, read-only'} · Reference data only</span>
    {editing?<form onSubmit={event=>{event.preventDefault();change.mutate('update');}}><label>Update content<textarea required maxLength={64000} value={content} onChange={event=>setContent(event.target.value)}/></label><label>Update source<input required maxLength={2000} value={source} onChange={event=>setSource(event.target.value)}/></label><div className="run-controls"><button className="primary-button" disabled={change.isPending||!content.trim()||!source.trim()}>Save memory update</button><button type="button" className="quiet-button" disabled={change.isPending} onClick={()=>setEditing(false)}>Cancel editing</button></div></form>
      :<><p>{record.content}</p><small>Source:{record.source}</small></>}
    {mutable&&!editing&&<div className="run-controls"><button className="quiet-button" disabled={change.isPending} onClick={()=>{setContent(record.content);setSource(record.source);setEditing(true);setConfirm(false);change.reset();}}>Edit memory</button><button className="quiet-button" disabled={change.isPending} onClick={()=>{setConfirm(true);change.reset();}}>Invalidate record</button></div>}
    {confirm&&!editing&&<div><p className="hint">Once invalidated, it no longer appears in search; the record is not permanently deleted. Invalidate this record?</p><div className="run-controls"><button className="secondary-button" disabled={change.isPending} onClick={()=>change.mutate('invalidate')}>Confirm invalidation</button><button className="quiet-button" disabled={change.isPending} onClick={()=>setConfirm(false)}>Keep record</button></div></div>}
    {mutable&&canIndex&&!editing&&!confirm&&<button className="quiet-button" disabled={index.isPending||change.isPending} onClick={()=>index.mutate()}>Build semantic index</button>}
    <Failure error={change.error}/><Failure error={index.error}/>
  </article>;
}
