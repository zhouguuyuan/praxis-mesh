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
  return <section className="gateway-pool-editor" aria-label={`${pool.label} 模型池`}>
    <div className="gateway-section-heading"><h3>{pool.label}</h3><span>{pool.id==='super'?'统筹与合成':'局部执行与分析'}</span></div>
    <p className="gateway-note">运行中：{pool.running.map(label).join(' → ')}</p>
    {pool.target_format==='provider_models'&&<p className="gateway-note">当前为兼容 HTTP 池，可直接编辑 HTTP 成员；不自动迁移网关配置。</p>}
    <ol>{members.map((id,index)=><li key={id}><div><strong>{label(id)}</strong><small>{configuration.catalog.find(target=>target.id===id)?.provider??configuration.catalog.find(target=>target.id===id)?.agent??'原生执行目标'}{configuration.catalog.find(target=>target.id===id)?.capabilities?.includes('native_session')?' · 原生执行':''}</small></div><div className="gateway-member-actions"><button className="secondary-button" type="button" aria-label={`上移 ${id}`} disabled={save.isPending||index===0} onClick={()=>move(index,-1)}>上移</button><button className="secondary-button" type="button" aria-label={`下移 ${id}`} disabled={save.isPending||index===members.length-1} onClick={()=>move(index,1)}>下移</button><button className="quiet-button" type="button" aria-label={`移除 ${id}`} disabled={save.isPending||members.length===1} title={members.length===1?'模型池至少保留一个执行目标':undefined} onClick={()=>update(members.filter(value=>value!==id))}>移除</button></div></li>)}</ol>
    <div className="gateway-add-member"><label>添加到 {pool.label}<select aria-label={`添加到 ${pool.label}`} value={selection} disabled={save.isPending||!available.length} onChange={event=>setSelection(event.target.value)}><option value="">{available.length?'选择已有执行目标':'所有可用目标已在池中'}</option>{available.map(target=><option key={target.id} value={target.id}>{target.model}（{target.provider??target.agent??target.id}）</option>)}</select></label><button className="secondary-button" type="button" disabled={!selection||save.isPending} onClick={()=>{update([...members,selection]);setSelection('');}}>添加成员</button></div>
    <div className="gateway-editor-footer"><button className="primary-button" type="button" disabled={!changed||save.isPending||refreshing} onClick={()=>save.mutate()}>{save.isPending?'保存中…':`保存 ${pool.label} 候选`}</button>{changed&&<button className="quiet-button" type="button" disabled={save.isPending} onClick={()=>{setMembers(pool.candidate);setDirty(false);save.reset();}}>撤销未保存修改</button>}</div>
    {save.error&&<p role="alert" className="error-box">{save.error instanceof Error?save.error.message:String(save.error)}</p>}
    {save.isSuccess&&<p role="status" className="gateway-saved">候选已保存，运行配置尚未改变。</p>}
  </section>;
}

export function GatewayPools() {
  const configuration=useQuery({queryKey:['gateway-pools'],queryFn:async()=>{
    const value=await request<Configuration>('/gateway/pools');
    if(value.schema!=='praxismesh.gateway-pools/1')throw new Error('网关管理接口版本不兼容，请更新平台。');
    return value;
  },retry:false});
  return <section className="gateway-pool-management" aria-label="Super/Sub 管理">
    <div className="gateway-section-heading"><h2>Super / Sub 模型池</h2><button className="quiet-button" type="button" disabled={configuration.isFetching} onClick={()=>void configuration.refetch()}>刷新配置</button></div>
    <p className="gateway-note">选择成员并调整先后顺序，不需要手写配置。保存只更新候选；发布后才会改变实际运行池，不会新增费用或自动切换账号。</p>
    {configuration.isPending&&<p role="status">正在读取可选目标…</p>}
    {configuration.error&&<p role="alert" className="error-box">{configuration.error instanceof Error?configuration.error.message:String(configuration.error)}</p>}
    {configuration.data?.available&&<><div className="gateway-editor-grid">{configuration.data.pools.map(pool=><PoolEditor key={pool.id} pool={pool} configuration={configuration.data!} refreshing={configuration.isFetching}/>)}</div>{configuration.data.pending_changes&&<p className="notice">有尚未发布的模型池修改。实际运行仍使用上方“运行中”的成员；请在网关现有发布流程中验证并应用。</p>}</>}
    {configuration.data&&!configuration.data.available&&<p>尚未连接支持模型池管理的网关。</p>}
  </section>;
}
