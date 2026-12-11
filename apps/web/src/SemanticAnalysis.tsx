import { useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { ProjectMap, RuntimeInfo } from './data';
import { statusLabel } from './data';
import { request } from './api';

export function SemanticAnalysis({workspaceId,runtimes,onTasks}:{workspaceId:string;runtimes:RuntimeInfo[];onTasks:()=>void}) {
  const cache=useQueryClient();
  const [subRuntime,setSubRuntime]=useState('');
  const [superRuntime,setSuperRuntime]=useState('');
  const [subModel,setSubModel]=useState('');
  const [superModel,setSuperModel]=useState('');
  const [calls,setCalls]=useState(2);
  const [timeout,setTimeout]=useState(60);
  const [access,setAccess]=useState('read-only');
  const [refresh,setRefresh]=useState(false);
  const [confirmed,setConfirmed]=useState(false);
  const analysis=useMutation({retry:false,mutationFn:()=>request<ProjectMap>(`/workspaces/${workspaceId}/map/understand`,{
    method:'POST',body:JSON.stringify({sub_runtime:subRuntime,super_runtime:superRuntime,
      ...(subModel?{sub_model:subModel}:{}),...(superModel?{super_model:superModel}:{}),
      max_sub_calls:calls,timeout,access,refresh,execute:confirmed})}),
    onSuccess:data=>{cache.setQueryData(['map',workspaceId],data);void cache.invalidateQueries({queryKey:['map-maintenance',workspaceId]});},
    onError:()=>{void cache.invalidateQueries({queryKey:['map',workspaceId]});},
    onSettled:()=>{setConfirmed(false);void cache.invalidateQueries({queryKey:['tasks',workspaceId]});}});
  const selected=[subRuntime,superRuntime].map(name=>runtimes.find(runtime=>runtime.id===name));
  const available=selected.every(runtime=>runtime?.available===true);
  const readonlyAvailable=access!=='read-only'||selected.every(runtime=>runtime?.capabilities?.read_only===true);
  const result=analysis.data?.semantic.analysis;
  const options=runtimes.map(runtime=><option key={runtime.id} value={runtime.id} disabled={!runtime.available}>{runtime.id}{!runtime.available?'（不可用）':''}</option>);
  return <section className="run-panel" aria-label="无头项目语义分析"><h3>Sub / Super 语义分析</h3>
    <p className="hint">结构扫描不调用模型。这里会把有界结构摘要和平台按作用域构建的参考上下文交给所选 Runtime，由 Sub 理解局部、Super 合成区划；网页不额外读取或打包源码片段，不选择账号、不重试或失败升级。推断不等于运行验证。</p>
    <details><summary>配置本次无头分析</summary><form onSubmit={event=>{event.preventDefault();if(confirmed&&available&&readonlyAvailable)analysis.mutate();}}>
      <fieldset disabled={analysis.isPending} className="semantic-fields">
        <label>Sub Runtime<select aria-label="Sub Runtime" required value={subRuntime} onChange={event=>{setSubRuntime(event.target.value);setConfirmed(false);}}><option value="">明确选择局部分析 Runtime</option>{options}</select></label>
        <label>Sub 模型（可选）<input value={subModel} onChange={event=>{setSubModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="留空沿用该 Runtime 的原生配置"/></label>
        <label>Super Runtime<select aria-label="Super Runtime" required value={superRuntime} onChange={event=>{setSuperRuntime(event.target.value);setConfirmed(false);}}><option value="">明确选择全局合成 Runtime</option>{options}</select></label>
        <label>Super 模型（可选）<input value={superModel} onChange={event=>{setSuperModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="请求模型不等于实际服务模型"/></label>
        <label>最多 Sub 调用次数<input type="number" min="1" max="8" step="1" required value={calls} onChange={event=>{setCalls(Number(event.target.value));setConfirmed(false);}}/></label>
        <label>每次调用时限（秒）<input type="number" min="1" max="300" required value={timeout} onChange={event=>{setTimeout(Number(event.target.value));setConfirmed(false);}}/></label>
        <label>原生访问模式<select aria-label="语义分析访问模式" value={access} onChange={event=>{setAccess(event.target.value);setConfirmed(false);}}><option value="read-only">要求原生只读；不支持则拒绝</option><option value="read-write">明确沿用原生可写权限与审批</option></select></label>
        <label className="permission-choice"><input type="checkbox" checked={refresh} onChange={event=>{setRefresh(event.target.checked);setConfirmed(false);}}/>明确重新分析，跳过可用语义缓存</label>
        <p className="hint">本次最多 {calls} 次 Sub 加 1 次 Super，每次最多 {timeout} 秒；预算不足保留部分／未知状态。只读模式不是提示词约束；Runtime 不支持时不会自动扩大权限。</p>
        {!readonlyAvailable&&available&&<p className="notice">所选 Runtime 没有声明原生只读能力；请更换 Runtime，或在了解权限后明确选择原生可写模式。</p>}
        <label className="permission-choice"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>确认将分析上下文交给所选 Runtime，可能发送到其外部服务并消耗额度</label>
        <button className="primary-button" disabled={!confirmed||!available||!readonlyAvailable||analysis.isPending}>显式执行本次 Sub / Super 分析</button>
      </fieldset>
    </form></details>
    {analysis.isPending&&<p role="status" className="notice">正在执行原生分析。关闭页面不等于取消；可去任务页查看实际 Run 并明确取消，不会自动重放。</p>}
    {analysis.error&&<p role="alert" className="inline-error">{analysis.error instanceof Error?analysis.error.message:String(analysis.error)}；没有自动重试，已产生的 Task／Run 记录保留。</p>}
    {result&&<div className="memory-record"><p>本次分析状态：{statusLabel(result.status)}；地图理解：{statusLabel(analysis.data?.semantic.model_understanding)}。请切换到语义区划查看；模型推断仍未经过运行验证。</p>
      {result.errors?.map((error,index)=><p className="notice" key={index}>{error.tier}：{error.status}；{JSON.stringify(error.error??{})}</p>)}
      {result.runtime_runs?.map((run,index)=><p key={`${run.run_id??run.task_id}/${index}`}><strong>{run.tier}</strong> / {run.runtime} / {statusLabel(run.status)}{run.cache_reused?'（复用历史记录，不重新调用）':''}<br/>Task：{run.task_id}；Run：{run.run_id??'未取得，不代表未启动'}<br/>请求模型：{run.requested_model??'原生配置'}；实际模型：{typeof run.served_model==='string'?run.served_model:'未报告'}</p>)}
    </div>}
    <button className="quiet-button" onClick={onTasks}>查看分析任务与实际 Run</button>
  </section>;
}
