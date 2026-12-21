import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { request } from './api';
import { serviceHint } from './gatewayData';
import './RunOptions.css';

interface Target { id:string;model:string;channel:string;task_supported:boolean;available:boolean;reason:string|null }
export interface Catalog { source:'running';executed:false;targets:Target[] }
interface NativeChannel { id:string;task_supported:boolean;available:boolean;reason:string|null;authentication_verified:false;generation_verified:false;served_model:null;selected_account:null }
interface NativeCatalog { schema:'orchestra.execution-targets.v1';source:'unconfigured';executed:false;availability_scope:'local_prerequisites_only';channels:NativeChannel[] }
type ExecutionMode = 'managed'|'native';

export function useExecutionTargets(revision:number,enabled:boolean) {
  return useQuery({queryKey:['plugin-execution-targets','orchestra',revision],enabled,retry:false,
    queryFn:async()=>{
      const result=await request<Catalog>('/plugins/orchestra/execution-targets');
      if(!Array.isArray(result.targets))throw new Error('执行目录格式不兼容，请检查执行器版本。');
      return result;
    }});
}

export function useRunOptions(runtime:string,taskId:string,connectionRevision:number,nativeSupported=false) {
  const key=JSON.stringify([taskId,runtime,connectionRevision]);
  const [saved,setSaved]=useState<{key:string;mode:ExecutionMode;channel:string;model:string;timeout:string}>({key,mode:'managed',channel:'',model:'',timeout:''});
  const value=saved.key===key?saved:{key,mode:'managed' as ExecutionMode,channel:'',model:'',timeout:''};
  const mode:ExecutionMode=runtime==='orchestra'&&value.mode==='native'?'native':'managed';
  const change=(field:'mode'|'channel'|'model'|'timeout',text:string)=>{
    if(field==='mode')setSaved({...value,mode:text==='native'?'native':'managed',channel:'',model:''});
    else if(field==='channel')setSaved({...value,channel:text,model:''});
    else setSaved({...value,[field]:text});
  };
  const catalog=useExecutionTargets(connectionRevision,runtime==='orchestra'&&mode==='managed');
  const nativeCatalog=useQuery({queryKey:['plugin-native-channels',runtime,connectionRevision],
    queryFn:()=>request<NativeCatalog>(`/plugins/${encodeURIComponent(runtime)}/native-channels`),enabled:runtime==='orchestra'&&mode==='native'&&nativeSupported,retry:false});
  const model=value.model.trim();
  const channel=value.channel.trim();
  const seconds=value.timeout.trim()?Number(value.timeout):undefined;
  const timeoutError=seconds!==undefined&&(!Number.isFinite(seconds)||(mode==='native'?(seconds<1||seconds>3600):(seconds<=0||seconds>86400)));
  const target=catalog.data?.targets.find(item=>item.id===model);
  const nativeChannel=nativeCatalog.data?.channels.find(item=>item.id===channel);
  const blocker=timeoutError?(mode==='native'?'原生模式超时须在 1 到 3600 秒之间。':'超时须大于 0 且不超过 86400 秒。')
    : model.startsWith('-')||/[\u0000-\u001f\u007f]/.test(model)?'模型或目标标识不能包含命令选项或控制字符。'
    : runtime==='orchestra'?(mode==='native'
      ?(!nativeSupported?'当前执行器不再声明原生任务能力；不会自动切换到托管模式，请检查执行器版本。':nativeCatalog.isPending?'正在读取免网关原生渠道。':nativeCatalog.isError?'无法读取原生渠道；请刷新重试。'
        : !nativeChannel?.task_supported||!nativeChannel.available?'请选择一个本地执行前提满足的原生渠道。':'')
      :(catalog.isPending?'正在读取运行中的执行目标。':catalog.isError?'无法读取执行目标；请检查模型调度的服务连接并刷新。'
        : !target?.task_supported||!target.available?'请选择一个本地执行前提满足的任务目标。':'')):'';
  const parameters={
    ...(runtime==='orchestra'&&mode==='native'?{execution_mode:'native' as const,...(channel?{channel}:{})}:{}),
    ...(model?{model}:{}),
    ...(seconds!==undefined&&!timeoutError?{timeout:seconds}:{}),
  };
  const chooseTarget=(model:string)=>setSaved({...value,key:JSON.stringify([taskId,'orchestra',connectionRevision]),mode:'managed',channel:'',model});
  return {value,mode,nativeSupported,change,chooseTarget,catalog,nativeCatalog,blocker,parameters};
}

export function RunOptions({runtime,state,disabled}:{runtime:string;state:ReturnType<typeof useRunOptions>;disabled:boolean}) {
  if(!runtime)return null;
  const {value,mode,nativeSupported,change,catalog,nativeCatalog}=state;
  return <div className="execution-options">
    {runtime==='orchestra'?<div>
      <label>执行模式<select aria-label="执行模式" value={mode} disabled={disabled} onChange={event=>change('mode',event.target.value)}>
        <option value="managed">托管网关目标（需模型服务）</option>
        {(nativeSupported||mode==='native')&&<option value="native" disabled={!nativeSupported}>免网关原生（无需模型服务）</option>}
      </select></label>
      {!nativeSupported&&<p className="hint">当前执行器未声明免网关原生任务能力。请在「模型调度 → 服务连接」检查版本。</p>}
      {mode==='native'?<>
        <label>原生渠道<select aria-label="原生渠道" value={value.channel} disabled={disabled||nativeCatalog.isPending||nativeCatalog.isError} onChange={event=>change('channel',event.target.value)}>
          <option value="">选择免网关原生渠道</option>
          {nativeCatalog.data?.channels.map(ch=><option key={ch.id} value={ch.id} disabled={!ch.task_supported||!ch.available}>{ch.id}{!ch.task_supported?'（不支持任务）':!ch.available?'（本地前提未满足）':''}</option>)}
        </select></label>
        <label>原生模型（可选）<input maxLength={200} value={value.model} disabled={disabled} onChange={event=>change('model',event.target.value)} placeholder="留空保留本机原生默认"/></label>
        <p className="hint">免网关原生直接调用本机原生 CLI，无需启动模型服务。目录只检查 CLI 本地前提；账号认证、额度、原生权限和模型任务均未由目录验证。</p>
        {nativeCatalog.isError&&<p className="error-box" role="alert">{serviceHint(nativeCatalog.error.message)}</p>}
        {nativeCatalog.isSuccess&&!nativeCatalog.data.channels.some(ch=>ch.task_supported&&ch.available)&&<p className="hint">尚无满足本地执行前提的原生渠道。请检查本机原生 CLI 安装后刷新。</p>}
        <button className="quiet-button" type="button" disabled={disabled||nativeCatalog.isFetching} onClick={()=>void nativeCatalog.refetch()}>刷新原生渠道</button>
        {nativeCatalog.data?.channels.filter(ch=>!ch.available).map(ch=><p className="hint" key={ch.id}>{ch.id}：{ch.reason??'此渠道当前不可用于任务。'}</p>)}
      </>:<>
        <label>执行目标<select aria-label="执行目标" value={value.model} disabled={disabled||catalog.isPending||catalog.isError} onChange={event=>change('model',event.target.value)}>
          <option value="">选择已配置的任务执行目标</option>
          {catalog.data?.targets.map(target=><option key={target.id} value={target.id} disabled={!target.task_supported||!target.available}>{target.id} · {target.model}{!target.task_supported?'（不支持任务）':!target.available?'（本地前提未满足）':''}</option>)}
        </select></label>
        <p className="hint">选择的是目标 ID，不是模型名。目录只描述运行配置与本地前提；账号认证、额度、原生权限和模型任务均未由目录验证。</p>
        {catalog.isError&&<p className="error-box" role="alert">{serviceHint(catalog.error.message)}</p>}
        {catalog.isSuccess&&!catalog.data.targets.some(target=>target.task_supported&&target.available)&&<p className="hint">尚无满足本地执行前提的任务目标。请在「模型调度」检查模型池，按实例发布流程生效后刷新；候选不等于运行配置。</p>}
        <button className="quiet-button" type="button" disabled={disabled||catalog.isFetching} onClick={()=>void catalog.refetch()}>刷新执行目标</button>
        {catalog.data?.targets.filter(target=>!target.available).map(target=><p className="hint" key={target.id}>{target.id}：{serviceHint(target.reason??'此目标当前不可用于任务。')}</p>)}
      </>}
    </div>:<label>模型或别名（可选）<input maxLength={200} value={value.model} disabled={disabled} onChange={event=>change('model',event.target.value)} placeholder="留空沿用项目或 Runtime 配置"/></label>}
    <label>本次超时（秒，可选）<input type="number" min={mode==='native'?'1':'0.001'} max={mode==='native'?'3600':'86400'} step="any" value={value.timeout} disabled={disabled} onChange={event=>change('timeout',event.target.value)} placeholder="留空沿用配置，不修改默认值"/></label>
  </div>;
}
