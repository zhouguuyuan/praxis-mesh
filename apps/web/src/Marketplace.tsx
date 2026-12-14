import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { request } from './api';
import './Marketplace.css';

interface Entry { id:string;repository:string;revision:string;version:string;description:string;deployment_permissions:string[] }
interface Service { status:string;running?:boolean;url?:string;provider_status?:string }
interface Installed { id:string;version:string;enabled:boolean;source?:{deployment?:{service_state?:Service;previous_version?:string;runtime?:{native?:unknown}}} }
interface Deployment { status:string;service?:Service;changed:boolean }
interface Selection { entry:Entry;action:'deploy'|'upgrade'|'activate';version:string }

export function Marketplace() {
  const cache=useQueryClient();
  const [selected,setSelected]=useState<Selection>();
  const [grants,setGrants]=useState<string[]>([]);
  const [installOnly,setInstallOnly]=useState(false);
  const entries=useQuery({queryKey:['plugin-marketplace'],queryFn:()=>request<{plugins:Entry[]}>('/plugins/marketplace')});
  const installed=useQuery({queryKey:['plugins'],queryFn:()=>request<{plugins:Installed[];profile:string}>('/plugins')});
  const refresh=async()=>{await Promise.all([
    cache.invalidateQueries({queryKey:['plugins']}),cache.invalidateQueries({queryKey:['capabilities']}),
    cache.invalidateQueries({queryKey:['gateway']}),cache.invalidateQueries({queryKey:['runtimes']}),
    cache.invalidateQueries({queryKey:['plugin-execution-targets']}),
    cache.invalidateQueries({queryKey:['plugin-native-channels']}),
  ]);};
  const service=useMutation({mutationFn:({id,action}:{id:string;action:'on'|'off'|'status'})=>request<Service>(`/plugins/${encodeURIComponent(id)}/service/${action}`,{method:'POST'}),onSuccess:refresh});
  const operation=useMutation({mutationFn:({entry,action,version}:Selection)=>request<Deployment>(`/plugins/${encodeURIComponent(entry.id)}/${action}`,
    {method:'POST',body:JSON.stringify({granted_permissions:grants,...(action==='deploy'&&installOnly?{start_service:false}:{}),...(action!=='deploy'?{version}:{}),...(action==='upgrade'?{revision:entry.revision}:{})})}),
    onSuccess:async()=>{service.reset();await refresh();setSelected(undefined);},
    onError:async()=>{service.reset();await refresh();},
  });
  const busy=operation.isPending||service.isPending;
  const choose=(entry:Entry,action:Selection['action'],version=entry.version)=>{
    operation.reset();setGrants([]);setInstallOnly(false);setSelected({entry,action,version});
  };
  const error=entries.error??installed.error??operation.error??service.error;
  const actionLabel=selected?.action==='upgrade'?`Upgrade to ${selected.version}`:selected?.action==='activate'?`Switch back to ${selected.version}`:installOnly?'Install executor only':'Deploy and enable';
  return <section aria-label="Plugin marketplace">
    <h2>Plugin marketplace</h2>
    <p className="muted">An independent project, integrated on demand. Deployment installs a dedicated environment (optionally install-only without starting the resident service; gateway-free native mode still works while the service is stopped) and does not take over existing configuration.</p>
    {error&&<p role="alert" className="error-box">{error instanceof Error?error.message:String(error)}</p>}
    {entries.isPending&&<p className="notice">Reading pinned marketplace index…</p>}
    {entries.data?.plugins.map(entry=>{
      const current=installed.data?.plugins.find(plugin=>plugin.id===entry.id);
      const deployed=current?.source?.deployment;
      const observed=service.variables?.id===entry.id&&service.isSuccess?service.data:deployed?.service_state;
      const previous=deployed?.previous_version;
      return <article className="marketplace-entry" key={entry.id}>
        <div><h3>{entry.id==='orchestra'?'Orchestra':entry.id}</h3><p>{entry.description}</p>
          <p className="hint">Independent MIT project · Version {entry.version} · Pinned commit {entry.revision.slice(0,12)}</p>
          <a href={`https://github.com/${entry.repository}`} target="_blank" rel="noreferrer">View independent source and license</a>
          {deployed&&<p className="hint">Deployed version {current.version}</p>}
          {deployed&&<p role="status">{observed?.status==='ready'?'Local service ready':observed?.status==='off'?'Service stopped':observed?.status==='not_started'?'Executor installed only; service not started':'Software deployed; service status unconfirmed'}{!!deployed.runtime?.native&&'; this version declares gateway-free native tasks, but the local CLI and native permissions still need checking'}; Provider and model tasks have not been accepted.</p>}
          {observed?.url&&<p className="hint">Local address:{observed.url} {observed.status==='ready'&&<a href={observed.url} target="_blank" rel="noreferrer">Open Orchestra console</a>}</p>}
        </div>
        <div className="actions">
          {!deployed&&<button className="primary-button" disabled={busy||installed.isPending||!!installed.error} onClick={()=>choose(entry,'deploy')}>Deploy and enable</button>}
          {deployed&&<>
            {current.version!==entry.version&&<button className="primary-button" disabled={busy} onClick={()=>choose(entry,'upgrade')}>Upgrade to {entry.version}</button>}
            {previous&&previous!==current.version&&<button className="secondary-button" disabled={busy} onClick={()=>choose(entry,'activate',previous)}>Switch back to {previous}</button>}
            <button className="primary-button" disabled={busy||!current.enabled} onClick={()=>service.mutate({id:entry.id,action:'on'})}>Enable service</button>
            <button className="secondary-button" disabled={busy} onClick={()=>service.mutate({id:entry.id,action:'off'})}>Disable service</button>
            <button className="quiet-button" disabled={busy} onClick={()=>service.mutate({id:entry.id,action:'status'})}>Refresh status</button>
          </>}
        </div>
      </article>;
    })}
    {operation.isPending&&<p role="status" className="notice">Preparing the selected version and checking owned services; do not submit again. Failures keep a private log; the actual receipt is authoritative for recovery results.</p>}
    {operation.isSuccess&&<p role="status" className="notice">The selected version operation is complete. Software readiness does not mean account authentication or model tasks are accepted; production configuration is not imported automatically.</p>}
    <Dialog.Root open={!!selected} onOpenChange={open=>{if(!open&&!busy)setSelected(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>{selected?.action==='deploy'?'Deploy ':''}{selected?.action==='deploy'?(selected.entry.id==='orchestra'?'Orchestra':selected.entry.id):actionLabel}</Dialog.Title>
      <Dialog.Description>{selected?.action==='deploy'?(installOnly?'This installs the selected pinned version and its dependencies over the network into a separate Python environment, without creating or starting a resident service; gateway-free native tasks remain usable while the local service is stopped. Existing client settings, production configuration and authentication are not overwritten.':'This installs the selected pinned version and its dependencies over the network, creating a separate Python environment and a user-level resident service. Existing client settings, production configuration and authentication are not overwritten.'):'Upgrading first installs and verifies the pinned version over the network; switching back uses only the deployed environment. Switching stops the old plugin service and keeps the existing plugin configuration; the new version’s service uses a separate ledger and the old ledger is not migrated. The old environment and data are kept; services that were stopped are not started automatically. If switching fails, the old version is restored where possible, and a failed restore is reported explicitly.'}Explicitly grant the required permissions.</Dialog.Description>
      {selected?.entry.deployment_permissions.map(permission=><label className="permission-choice" key={permission}><input type="checkbox" checked={grants.includes(permission)} disabled={busy} onChange={event=>setGrants(current=>event.target.checked?[...current,permission]:current.filter(value=>value!==permission))}/>{permission}</label>)}
      {selected?.action==='deploy'&&<label className="permission-choice"><input type="checkbox" checked={installOnly} disabled={busy} onChange={event=>setInstallOnly(event.target.checked)}/>Install executor only, without starting a service</label>}
      <p className="hint">A successful software deployment does not mean Provider login or model execution succeeded. Later tasks still follow native Harness permissions.</p>
      {operation.error&&<p role="alert">{operation.error instanceof Error?operation.error.message:String(operation.error)}</p>}
      <button className="primary-button" disabled={busy||!selected||selected.entry.deployment_permissions.some(permission=>!grants.includes(permission))} onClick={()=>selected&&operation.mutate(selected)}>{operation.isPending?'Processing…':actionLabel}</button>
      <Dialog.Close className="quiet-button" disabled={busy}>Cancel</Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
