import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { request } from './api';
import './RunOptions.css';

interface Target { id:string;model:string;channel:string;task_supported:boolean;available:boolean;reason:string|null }
interface Catalog { source:'running';executed:false;targets:Target[] }
interface NativeChannel { id:string;task_supported:boolean;available:boolean;reason:string|null;authentication_verified:false;generation_verified:false;served_model:null;selected_account:null }
interface NativeCatalog { schema:'orchestra.execution-targets.v1';source:'unconfigured';executed:false;availability_scope:'local_prerequisites_only';channels:NativeChannel[] }
type ExecutionMode = 'managed'|'native';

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
  const catalog=useQuery({queryKey:['plugin-execution-targets',runtime,connectionRevision],
    queryFn:()=>request<Catalog>(`/plugins/${encodeURIComponent(runtime)}/execution-targets`),enabled:runtime==='orchestra'&&mode==='managed',retry:false});
  const nativeCatalog=useQuery({queryKey:['plugin-native-channels',runtime,connectionRevision],
    queryFn:()=>request<NativeCatalog>(`/plugins/${encodeURIComponent(runtime)}/native-channels`),enabled:runtime==='orchestra'&&mode==='native'&&nativeSupported,retry:false});
  const model=value.model.trim();
  const channel=value.channel.trim();
  const seconds=value.timeout.trim()?Number(value.timeout):undefined;
  const timeoutError=seconds!==undefined&&(!Number.isFinite(seconds)||(mode==='native'?(seconds<1||seconds>3600):(seconds<=0||seconds>86400)));
  const target=catalog.data?.targets.find(item=>item.id===model);
  const nativeChannel=nativeCatalog.data?.channels.find(item=>item.id===channel);
  const blocker=timeoutError?(mode==='native'?'Native mode timeout must be between 1 and 3600 seconds.':'Timeout must be greater than 0 and no more than 86400 seconds.')
    : model.startsWith('-')||/[\u0000-\u001f\u007f]/.test(model)?'Model or target IDs must not contain command options or control characters.'
    : runtime==='orchestra'?(mode==='native'
      ?(!nativeSupported?'The current plugin no longer declares native task support; it will not switch to managed mode automatically. Check the plugin version.':nativeCatalog.isPending?'Reading gateway-free native channels.':nativeCatalog.isError?'Unable to read native channels; refresh and retry.'
        : !nativeChannel?.task_supported||!nativeChannel.available?'Select a native channel with local prerequisites satisfied.':'')
      :(catalog.isPending?'Reading execution targets from the running plugin.':catalog.isError?'Unable to read execution targets; check the plugin service and refresh.'
        : !target?.task_supported||!target.available?'Select a task target with local prerequisites satisfied.':'')):'';
  const parameters={
    ...(runtime==='orchestra'&&mode==='native'?{execution_mode:'native' as const,...(channel?{channel}:{})}:{}),
    ...(model?{model}:{}),
    ...(seconds!==undefined&&!timeoutError?{timeout:seconds}:{}),
  };
  return {value,mode,nativeSupported,change,catalog,nativeCatalog,blocker,parameters};
}

export function RunOptions({runtime,state,disabled}:{runtime:string;state:ReturnType<typeof useRunOptions>;disabled:boolean}) {
  if(!runtime)return null;
  const {value,mode,nativeSupported,change,catalog,nativeCatalog}=state;
  return <div className="execution-options">
    {runtime==='orchestra'?<div>
      <label>Execution mode<select aria-label="Execution mode" value={mode} disabled={disabled} onChange={event=>change('mode',event.target.value)}>
        <option value="managed">Managed gateway target (requires Orchestra service)</option>
        {(nativeSupported||mode==='native')&&<option value="native" disabled={!nativeSupported}>Gateway-free native (no Orchestra service required)</option>}
      </select></label>
      {!nativeSupported&&<p className="hint">The current Orchestra version does not report gateway-free native task support; to run natively without the gateway, upgrade Orchestra on the Extensions page first.</p>}
      {mode==='native'?<>
        <label>Native channel<select aria-label="Native channel" value={value.channel} disabled={disabled||nativeCatalog.isPending||nativeCatalog.isError} onChange={event=>change('channel',event.target.value)}>
          <option value="">Select gateway-free native channel</option>
          {nativeCatalog.data?.channels.map(ch=><option key={ch.id} value={ch.id} disabled={!ch.task_supported||!ch.available}>{ch.id}{!ch.task_supported?' (tasks unsupported)':!ch.available?' (local prerequisites unmet)':''}</option>)}
        </select></label>
        <label>Native model (optional)<input maxLength={200} value={value.model} disabled={disabled} onChange={event=>change('model',event.target.value)} placeholder="Leave blank to keep native local defaults"/></label>
        <p className="hint">Gateway-free native mode calls the local native CLI directly without starting the Orchestra service. The catalog checks only local CLI prerequisites; account authentication, quota, native permissions and model tasks are not verified by the catalog.</p>
        {nativeCatalog.isError&&<p className="error-box" role="alert">{nativeCatalog.error.message}</p>}
        {nativeCatalog.isSuccess&&!nativeCatalog.data.channels.some(ch=>ch.task_supported&&ch.available)&&<p className="hint">No native channel meets the local execution prerequisites yet. Check the local native CLI installation and refresh.</p>}
        <button className="quiet-button" type="button" disabled={disabled||nativeCatalog.isFetching} onClick={()=>void nativeCatalog.refetch()}>Refresh native channels</button>
        {nativeCatalog.data?.channels.filter(ch=>!ch.available).map(ch=><p className="hint" key={ch.id}>{ch.id}: {ch.reason??'This channel is currently unavailable for tasks.'}</p>)}
      </>:<>
        <label>Execution target<select aria-label="Execution target" value={value.model} disabled={disabled||catalog.isPending||catalog.isError} onChange={event=>change('model',event.target.value)}>
          <option value="">Select a configured task execution target</option>
          {catalog.data?.targets.map(target=><option key={target.id} value={target.id} disabled={!target.task_supported||!target.available}>{target.id} · {target.model}{!target.task_supported?' (tasks unsupported)':!target.available?' (local prerequisites unmet)':''}</option>)}
        </select></label>
        <p className="hint">You are selecting a target ID, not a model name. The catalog describes only running configuration and local prerequisites; account authentication, quota, native permissions and model tasks are not verified by the catalog.</p>
        {catalog.isError&&<p className="error-box" role="alert">{catalog.error.message}</p>}
        {catalog.isSuccess&&!catalog.data.targets.some(target=>target.task_supported&&target.available)&&<p className="hint">No task target meets the local execution prerequisites yet. Open the Orchestra console from the Extensions page, configure a target, apply it through its release flow and refresh; a candidate is not the running configuration.</p>}
        <button className="quiet-button" type="button" disabled={disabled||catalog.isFetching} onClick={()=>void catalog.refetch()}>Refresh execution targets</button>
        {catalog.data?.targets.filter(target=>!target.available).map(target=><p className="hint" key={target.id}>{target.id}: {target.reason??'This target is currently unavailable for tasks.'}</p>)}
      </>}
    </div>:<label>Model or alias (optional)<input maxLength={200} value={value.model} disabled={disabled} onChange={event=>change('model',event.target.value)} placeholder="Leave blank to use project or Runtime configuration"/></label>}
    <label>Timeout for this run (seconds, optional)<input type="number" min={mode==='native'?'1':'0.001'} max={mode==='native'?'3600':'86400'} step="any" value={value.timeout} disabled={disabled} onChange={event=>change('timeout',event.target.value)} placeholder="Leave blank to use configuration without changing defaults"/></label>
  </div>;
}
