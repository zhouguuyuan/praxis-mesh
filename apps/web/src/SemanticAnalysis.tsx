import { useEffect, useState } from 'react';
import { useMutation, useQueryClient } from '@tanstack/react-query';
import type { PickTask } from './Desk';
import { RunLink } from './Desk';
import type { ProjectMap, RuntimeInfo } from './data';
import { runtimeLabel, statusLabel } from './data';
import { request } from './api';

export function SemanticAnalysis({workspaceId,runtimes,onTasks,pick,result}:{workspaceId:string;runtimes:RuntimeInfo[];onTasks:()=>void;
  pick:PickTask;result?:ProjectMap['semantic']['analysis']}) {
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
  const recommended=runtimes.find(runtime=>runtime.available&&runtime.capabilities?.read_only===true)?.id??'';
  useEffect(()=>{if(recommended){setSubRuntime(value=>value||recommended);setSuperRuntime(value=>value||recommended);}},[recommended]);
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
  const options=runtimes.map(runtime=><option key={runtime.id} value={runtime.id} disabled={!runtime.available}>{runtimeLabel(runtime.id)}{!runtime.available?'（未就绪）':''}</option>);
  return <section className="run-panel semantic-analysis" aria-label="无头项目语义分析"><h3>AI 深入理解（可选）</h3>
    <p className="hint">需要解释各模块职责和协作关系时再运行。默认使用已安装、支持只读的运行环境，沿用其原生模型配置；最多 {calls} 次局部分析和 1 次全局合成，不自动重试或扩大权限。</p>
    <p>Sub：{runtimeLabel(subRuntime)||'尚未找到只读运行环境'}；Super：{runtimeLabel(superRuntime)||'尚未找到只读运行环境'}。</p>
    <form onSubmit={event=>{event.preventDefault();if(confirmed&&available&&readonlyAvailable)analysis.mutate();}}>
      <fieldset disabled={analysis.isPending} className="semantic-form">
        <details><summary>配置本次无头分析</summary><div className="semantic-fields">
          <label>Sub Runtime<select aria-label="Sub Runtime" required value={subRuntime} onChange={event=>{setSubRuntime(event.target.value);setConfirmed(false);}}><option value="">选择局部分析运行环境</option>{options}</select></label>
          <label>Sub 模型（可选）<input value={subModel} onChange={event=>{setSubModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="沿用原生配置"/></label>
          <label>Super Runtime<select aria-label="Super Runtime" required value={superRuntime} onChange={event=>{setSuperRuntime(event.target.value);setConfirmed(false);}}><option value="">选择全局合成运行环境</option>{options}</select></label>
          <label>Super 模型（可选）<input value={superModel} onChange={event=>{setSuperModel(event.target.value);setConfirmed(false);}} maxLength={200} placeholder="沿用原生配置"/></label>
          <label>最多 Sub 调用次数<input type="number" min="1" max="8" step="1" required value={calls} onChange={event=>{setCalls(Number(event.target.value));setConfirmed(false);}}/></label>
          <label>每次调用时限（秒）<input type="number" min="1" max="300" required value={timeout} onChange={event=>{setTimeout(Number(event.target.value));setConfirmed(false);}}/></label>
          <label>原生访问模式<select aria-label="语义分析访问模式" value={access} onChange={event=>{setAccess(event.target.value);setConfirmed(false);}}><option value="read-only">原生只读</option><option value="read-write">明确沿用原生可写权限与审批</option></select></label>
          <label className="permission-choice"><input type="checkbox" checked={refresh} onChange={event=>{setRefresh(event.target.checked);setConfirmed(false);}}/>重新分析，不复用有效缓存</label>
        </div></details>
        {!readonlyAvailable&&available&&<p className="notice">所选运行环境不支持原生只读，请在高级配置中更换；不会自动扩大权限。</p>}
        {!available&&<p className="notice">尚未找到可用运行环境。请在 Agent 页连接本机运行环境，或在高级配置中选择。</p>}
        <label className="permission-choice"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>确认将分析上下文交给所选 Runtime，可能发送到其外部服务并消耗额度</label>
        <button className="primary-button" disabled={!confirmed||!available||!readonlyAvailable||analysis.isPending}>{analysis.isPending?'正在深入理解…':'开始 AI 深入理解'}</button>
      </fieldset>
    </form>
    {analysis.isPending&&<p role="status" className="notice">正在运行。关闭页面不等于取消，可在任务页查看或取消实际执行。</p>}
    {analysis.error&&<p role="alert" className="inline-error">{analysis.error instanceof Error?analysis.error.message:String(analysis.error)}；没有自动重试，执行记录已保留。</p>}
    {result&&<div className="memory-record"><p>本次分析状态：{statusLabel(result.status)}。结果可在上方“语义区划”查看。</p><details><summary>查看分析来源与执行记录</summary><p>AI 分析结果尚未经过项目运行验证。</p>{result.errors?.map((error,index)=><p className="notice" key={index}>{error.tier}：{statusLabel(error.status)}；{JSON.stringify(error.error??{})}</p>)}{result.runtime_runs?.map((run,index)=><p key={`${run.run_id??run.task_id}/${index}`}><strong>{run.tier}</strong> / {runtimeLabel(run.runtime)} / {statusLabel(run.status)}{run.cache_reused?'（复用历史记录，不重新调用）':''}<br/>Task：{run.task_id}；Run：{run.run_id??'尚未取得执行收据'}<br/>请求模型：{run.requested_model??'原生配置'}；实际模型：{typeof run.served_model==='string'?run.served_model:'未报告'}<br/><RunLink taskId={run.task_id} runId={run.run_id} pick={pick}/></p>)}</details></div>}
    <button className="quiet-button" onClick={onTasks}>查看分析任务与实际 Run</button>
  </section>;
}
