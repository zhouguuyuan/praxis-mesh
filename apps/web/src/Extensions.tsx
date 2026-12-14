import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { request } from './api';
import { ClientCapabilities } from './ClientCapabilities';
import { Marketplace } from './Marketplace';

interface Plugin {
  id:string; version:string; enabled:boolean; compatible:boolean; execution_supported:boolean;
  granted_permissions:string[]; manifest:{name?:string;description?:string;permissions:string[]};
  extensions:Array<{id:string;point:string;supported:boolean;reason?:string}>;
}

export function Extensions({workspaceId}:{workspaceId?:string}) {
  const cache=useQueryClient();
  const [source,setSource]=useState('directory');
  const [path,setPath]=useState('');
  const [repository,setRepository]=useState('');
  const [revision,setRevision]=useState('');
  const [subdirectory,setSubdirectory]=useState('');
  const [profile,setProfile]=useState('minimal');
  const [selected,setSelected]=useState<Plugin>();
  const [grants,setGrants]=useState<string[]>([]);
  const list=useQuery({queryKey:['plugins'],queryFn:()=>request<{plugins:Plugin[];profile:string}>('/plugins')});
  const changed=()=>{void cache.invalidateQueries({queryKey:['plugins']});void cache.invalidateQueries({queryKey:['capabilities']});};
  const install=useMutation({mutationFn:()=>request(source==='directory'?'/plugins/install-directory':'/plugins/install-github',
    {method:'POST',body:JSON.stringify(source==='directory'?{path}:{repository,revision,...(subdirectory?{subdirectory}:{})})}),onSuccess:changed});
  const toggle=useMutation({mutationFn:(plugin:Plugin)=>request(`/plugins/${encodeURIComponent(plugin.id)}/${plugin.enabled?'disable':'enable'}`,
    {method:'POST',...(plugin.enabled?{}:{body:JSON.stringify({granted_permissions:grants})})}),onSuccess:()=>{setSelected(undefined);changed();}});
  const apply=useMutation({mutationFn:()=>request<{blocked:Array<{id:string;message:string}>}>('/profile',{method:'POST',body:JSON.stringify({name:profile})}),onSuccess:changed});
  const error=list.error??install.error??toggle.error??apply.error;
  return <section>
    <Marketplace/>
    <ClientCapabilities key={workspaceId??'user'} workspaceId={workspaceId}/>
    <h2>Platform plugins and Profiles</h2><p className="muted">Disabled by default. Declared permissions are not an OS sandbox; third-party processes without verified isolation cannot be enabled.</p>
    {error&&<p role="alert" className="error-box">{String(error instanceof Error?error.message:error)}</p>}
    <form onSubmit={event=>{event.preventDefault();install.mutate();}}>
      <label>Installation source<select value={source} onChange={event=>setSource(event.target.value)}><option value="directory">Local plugin directory</option><option value="github">Pinned GitHub commit</option></select></label>
      {source==='directory'?<label>Plugin source directory<input required value={path} onChange={event=>setPath(event.target.value)} placeholder="/path/to/plugin"/></label>
      :<><label>GitHub owner/repo<input required value={repository} onChange={event=>setRepository(event.target.value)} placeholder="owner/repository"/></label><label>Full commit ID<input required pattern="[0-9a-fA-F]{40}" value={revision} onChange={event=>setRevision(event.target.value)}/></label><label>Plugin subdirectory in repository (optional)<input value={subdirectory} onChange={event=>setSubdirectory(event.target.value)} placeholder="examples/plugin; leave blank for repository root"/></label><p className="hint">This explicitly downloads the selected commit over the network; it does not run install scripts or enable anything automatically. The subdirectory must be a safe relative path without .. or symbolic links.</p></>}
      <button className="primary-button" disabled={install.isPending}>Install and keep disabled</button>
    </form>
    <form className="search-form" onSubmit={event=>{event.preventDefault();apply.mutate();}}>
      <label>Profile (current {list.data?.profile??'Unknown'})<select value={profile} onChange={event=>setProfile(event.target.value)}>{['minimal','developer','team','researcher','automation'].map(value=><option key={value}>{value}</option>)}</select></label>
      <button className="secondary-button" disabled={apply.isPending}>Apply selected Profile</button>
    </form>
    {apply.data?.blocked.map(row=><p className="notice" key={row.id}>{row.id}: {row.message}</p>)}
    {list.data?.plugins.length===0&&<p className="notice">No plugins installed. Minimal mode does not depend on non-core capabilities.</p>}
    {list.data?.plugins.map(plugin=><article className="feature-row" key={plugin.id}><div><h3>{plugin.manifest.name??plugin.id}</h3><p>{plugin.id} / {plugin.version} / {plugin.enabled?'Enabled':'Disabled'}</p><p>{plugin.manifest.description}</p><p>Compatibility:{plugin.compatible?'Matches version declaration':'Incompatible'}; execution support:{plugin.execution_supported?'Declarative extension implemented':'Contains unsupported execution methods'}</p>{plugin.extensions.map(extension=><p key={extension.id}>{extension.point} / {extension.id}: {extension.supported?'Supported':extension.reason??'Unsupported'}</p>)}</div>
      <button className="quiet-button" disabled={toggle.isPending} onClick={()=>{if(plugin.enabled)toggle.mutate(plugin);else{setSelected(plugin);setGrants([]);}}}>{plugin.enabled?'Disable':'Review permissions and enable'}</button></article>)}
    <Dialog.Root open={!!selected} onOpenChange={open=>{if(!open)setSelected(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>Review plugin permissions</Dialog.Title><Dialog.Description>Check only permissions you explicitly grant; ungranted permissions are never filled in automatically from the Manifest.</Dialog.Description>
      {selected?.manifest.permissions.length===0&&<p>This plugin declares no additional permissions.</p>}
      {selected?.manifest.permissions.map(permission=><label className="permission-choice" key={permission}><input type="checkbox" checked={grants.includes(permission)} onChange={event=>setGrants(current=>event.target.checked?[...current,permission]:current.filter(value=>value!==permission))}/>{permission}</label>)}
      {toggle.error&&<p role="alert">{String(toggle.error)}</p>}
      <button className="primary-button" disabled={toggle.isPending} onClick={()=>selected&&toggle.mutate(selected)}>Enable with selected permissions</button><Dialog.Close className="quiet-button">Cancel</Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
