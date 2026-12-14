import { useEffect, useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';

type Target={id:string;model:string;provider:string|null;agent:string|null;channel?:string|null;capabilities?:string[];legacy?:boolean};
type Pool={id:'super'|'sub';label:string;running:string[];candidate:string[];target_format?:'target_ids'|'provider_models'};
type Configuration={schema:string;configured:boolean;available:boolean;revision:string;catalog:Target[];pools:Pool[];pending_changes:boolean;published:false;notice?:string};

function PoolEditor({pool,configuration,refreshing}:{pool:Pool;configuration:Configuration;refreshing:boolean}) {
  const cache=useQueryClient();
  const [members,setMembers]=useState(pool.candidate);
  const [selection,setSelection]=useState('');
  const [dirty,setDirty]=useState(false);
  useEffect(()=>{if(!dirty)setMembers(pool.candidate);},[pool.candidate,dirty]);
  const label=(id:string)=>configuration.catalog.find(target=>target.id===id)?.model??id;
  const save=useMutation({retry:false,mutationFn:()=>request<Configuration>('/gateway/pools',{method:'PUT',body:JSON.stringify({pool:pool.id,targets:members,revision:configuration.revision})}),onSuccess:data=>{
    cache.setQueryData(['gateway-pools'],data);setDirty(false);
  }});
  function update(value:string[]) {setMembers(value);setDirty(true);save.reset();}
  function move(index:number,direction:number) {
    const next=[...members];[next[index],next[index+direction]]=[next[index+direction],next[index]];update(next);
  }
  const available=configuration.catalog.filter(target=>!members.includes(target.id)&&(pool.target_format==='provider_models'?!!target.provider:!target.legacy)&&!(pool.id==='sub'&&target.capabilities?.includes('native_session')&&!target.capabilities?.includes('native_task')));
  const changed=JSON.stringify(members)!==JSON.stringify(pool.candidate);
  return <section className="gateway-pool-editor" aria-label={`${pool.label} model pool`}>
    <div className="gateway-section-heading"><h3>{pool.label}</h3><span>{pool.id==='super'?'Coordination and synthesis':'Focused execution and analysis'}</span></div>
    <p className="gateway-note">Running:{pool.running.map(label).join(' → ')}</p>
    {pool.target_format==='provider_models'&&<p className="gateway-note">This is a compatible HTTP pool; HTTP members can be edited directly. Gateway configuration is not migrated automatically.</p>}
    <ol>{members.map((id,index)=><li key={id}><div><strong>{label(id)}</strong><small>{configuration.catalog.find(target=>target.id===id)?.provider??configuration.catalog.find(target=>target.id===id)?.agent??'Native execution target'}{configuration.catalog.find(target=>target.id===id)?.capabilities?.includes('native_session')?' · Native execution':''}</small></div><div className="gateway-member-actions"><button className="secondary-button" type="button" aria-label={`Move up ${id}`} disabled={save.isPending||index===0} onClick={()=>move(index,-1)}>Move up</button><button className="secondary-button" type="button" aria-label={`Move down ${id}`} disabled={save.isPending||index===members.length-1} onClick={()=>move(index,1)}>Move down</button><button className="quiet-button" type="button" aria-label={`Remove ${id}`} disabled={save.isPending||members.length===1} title={members.length===1?'A model pool must keep at least one execution target':undefined} onClick={()=>update(members.filter(value=>value!==id))}>Remove</button></div></li>)}</ol>
    <div className="gateway-add-member"><label>Add to {pool.label}<select aria-label={`Add to ${pool.label}`} value={selection} disabled={save.isPending||!available.length} onChange={event=>setSelection(event.target.value)}><option value="">{available.length?'Select an existing execution target':'All available targets are already in the pool'}</option>{available.map(target=><option key={target.id} value={target.id}>{target.model}({target.provider??target.agent??target.id})</option>)}</select></label><button className="secondary-button" type="button" disabled={!selection||save.isPending} onClick={()=>{update([...members,selection]);setSelection('');}}>Add member</button></div>
    <div className="gateway-editor-footer"><button className="primary-button" type="button" disabled={!changed||save.isPending||refreshing} onClick={()=>save.mutate()}>{save.isPending?'Saving…':`Save ${pool.label} candidate`}</button>{changed&&<button className="quiet-button" type="button" disabled={save.isPending} onClick={()=>{setMembers(pool.candidate);setDirty(false);save.reset();}}>Discard unsaved changes</button>}</div>
    {save.error&&<p role="alert" className="error-box">{save.error instanceof Error?save.error.message:String(save.error)}</p>}
    {save.isSuccess&&<p role="status" className="gateway-saved">Candidate saved; running configuration is unchanged.</p>}
  </section>;
}

export function GatewayPools() {
  const configuration=useQuery({queryKey:['gateway-pools'],queryFn:async()=>{
    const value=await request<Configuration>('/gateway/pools');
    if(value.schema!=='praxismesh.gateway-pools/1')throw new Error('Incompatible gateway management API version; update the platform.');
    return value;
  },retry:false});
  return <section className="gateway-pool-management" aria-label="Super/Sub management">
    <div className="gateway-section-heading"><h2>Super / Sub model pools</h2><button className="quiet-button" type="button" disabled={configuration.isFetching} onClick={()=>void configuration.refetch()}>Refresh configuration</button></div>
    <p className="gateway-note">Choose members and adjust their order without hand-written configuration. Saving updates only the candidate; the running pool changes only after publishing, without new costs or automatic account switching.</p>
    {configuration.isPending&&<p role="status">Reading available targets…</p>}
    {configuration.error&&<p role="alert" className="error-box">{configuration.error instanceof Error?configuration.error.message:String(configuration.error)}</p>}
    {configuration.data?.available&&<><div className="gateway-editor-grid">{configuration.data.pools.map(pool=><PoolEditor key={pool.id} pool={pool} configuration={configuration.data!} refreshing={configuration.isFetching}/>)}</div>{configuration.data.pending_changes&&<p className="notice">There are unpublished model pool changes. Execution still uses the “running” members above; verify and apply them through the gateway’s existing release flow.</p>}</>}
    {configuration.data&&!configuration.data.available&&<p>No gateway supporting model pool management is connected yet.</p>}
  </section>;
}
