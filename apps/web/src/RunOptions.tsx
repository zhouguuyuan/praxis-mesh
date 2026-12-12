import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { request } from './api';
import './RunOptions.css';

interface Target { id:string;model:string;channel:string;task_supported:boolean;available:boolean;reason:string|null }
interface Catalog { source:'running';executed:false;targets:Target[] }

export function useRunOptions(runtime:string,taskId:string,connectionRevision:number) {
  const key=JSON.stringify([taskId,runtime,connectionRevision]);
  const [saved,setSaved]=useState({key,model:'',timeout:''});
  const value=saved.key===key?saved:{key,model:'',timeout:''};
  const change=(field:'model'|'timeout',text:string)=>setSaved({...value,[field]:text});
  const catalog=useQuery({queryKey:['plugin-execution-targets',runtime,connectionRevision],
    queryFn:()=>request<Catalog>(`/plugins/${encodeURIComponent(runtime)}/execution-targets`),enabled:runtime==='orchestra',retry:false});
  const model=value.model.trim();
  const seconds=value.timeout.trim()?Number(value.timeout):undefined;
  const timeoutError=seconds!==undefined&&(!Number.isFinite(seconds)||seconds<=0||seconds>86400);
  const target=catalog.data?.targets.find(item=>item.id===model);
  const blocker=timeoutError?'超时须大于 0 且不超过 86400 秒。'
    : model.startsWith('-')||/[\u0000-\u001f\u007f]/.test(model)?'模型或目标标识不能包含命令选项或控制字符。'
    : runtime==='orchestra'?(catalog.isPending?'正在读取插件运行中的执行目标。':catalog.isError?'无法读取执行目标；请检查插件服务并刷新。'
      : !target?.task_supported||!target.available?'请选择一个本地执行前提满足的任务目标。':''):'';
  return {value,change,catalog,blocker,parameters:{...(model?{model}:{}),...(seconds!==undefined&&!timeoutError?{timeout:seconds}:{})}};
}

export function RunOptions({runtime,state,disabled}:{runtime:string;state:ReturnType<typeof useRunOptions>;disabled:boolean}) {
  if(!runtime)return null;
  const {value,change,catalog}=state;
  return <div className="execution-options">
    {runtime==='orchestra'?<div><label>执行目标<select aria-label="执行目标" value={value.model} disabled={disabled||catalog.isPending||catalog.isError} onChange={event=>change('model',event.target.value)}>
      <option value="">选择已配置的任务执行目标</option>
      {catalog.data?.targets.map(target=><option key={target.id} value={target.id} disabled={!target.task_supported||!target.available}>{target.id} · {target.model}{!target.task_supported?'（不支持任务）':!target.available?'（本地前提未满足）':''}</option>)}
    </select></label>
      <p className="hint">选择的是目标 ID，不是模型名。目录只描述运行配置与本地前提；账号认证、额度、原生权限和模型任务均未由目录验证。</p>
      {catalog.isError&&<p className="error-box" role="alert">{catalog.error.message}</p>}
      {catalog.isSuccess&&!catalog.data.targets.some(target=>target.task_supported&&target.available)&&<p className="hint">尚无满足本地执行前提的任务目标。请从扩展页打开 Orchestra 控制台，配置目标并按其发布流程生效后刷新；候选不等于运行配置。</p>}
      <button className="quiet-button" type="button" disabled={disabled||catalog.isFetching} onClick={()=>void catalog.refetch()}>刷新执行目标</button>
      {catalog.data?.targets.filter(target=>!target.available).map(target=><p className="hint" key={target.id}>{target.id}：{target.reason??'此目标当前不可用于任务。'}</p>)}
    </div>:<label>模型或别名（可选）<input maxLength={200} value={value.model} disabled={disabled} onChange={event=>change('model',event.target.value)} placeholder="留空沿用项目或 Runtime 配置"/></label>}
    <label>本次超时（秒，可选）<input type="number" min="0.001" max="86400" step="any" value={value.timeout} disabled={disabled} onChange={event=>change('timeout',event.target.value)} placeholder="留空沿用配置，不修改默认值"/></label>
  </div>;
}
