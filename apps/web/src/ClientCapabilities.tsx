import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { ArrowUpRight, Copy, RefreshCw, Search, X } from 'lucide-react';
import { request } from './api';
import './ClientCapabilities.css';

type Client = 'claude-code'|'codex';
interface Skill {name:string; description:string; scope:string; client:Client; path:string}
interface Hook {event:string; matcher:string; types:string[]; count:number; scope:string; source:string}
interface Recommendation {id:string;name:string;kind:string;client:string;description:string;source:string;docs:string;commands:Partial<Record<Client,string[]>>;note:string}
interface Discovery {skills:Skill[];hooks:Hook[];plugins:Array<{id:string;enabled:boolean;scope:string}>;warnings:string[];client_loaded:string;recommendations:Recommendation[]}
interface IntegrationReport {status:string;client_home:string;bundle:string;scope:string;changes:Array<{path:string;operation:string}>;hook_registered:boolean;client_loaded:string;settings_backups?:string[]}
type Installation = {client:Client;scope:'user'|'project';bundle:'skills'|'platform';workspace_id?:string};
const message=(error:unknown)=>error instanceof Error?error.message:String(error);
const scopeName=(scope:string)=>scope==='user'?'User':scope==='project'?'Project':scope.startsWith('plugin:')?`Plugin ${scope.slice(7)}`:'Local';

function Command({value}:{value:string}) {
  const [copied,setCopied]=useState(false);
  const [error,setError]=useState('');
  return <div className="cap-command"><code>{value}</code><button className="quiet-button" type="button" aria-label={`Copy ${value}`} onClick={()=>{
    setError('');void navigator.clipboard?.writeText(value).then(()=>setCopied(true)).catch(()=>setError('Clipboard unavailable; select and copy the command instead.'));
    if(!navigator.clipboard)setError('Clipboard unavailable; select and copy the command instead.');
  }}><Copy size={14}/>{copied?'Copied':'Copied'}</button>{error&&<small role="status">{error}</small>}</div>;
}

export function ClientCapabilities({workspaceId}:{workspaceId?:string}) {
  const cache=useQueryClient();
  const [tab,setTab]=useState<'skills'|'hooks'|'recommended'>('skills');
  const [search,setSearch]=useState('');
  const [filter,setFilter]=useState('all');
  const [client,setClient]=useState<Client>('claude-code');
  const [scope,setScope]=useState<'user'|'project'>(workspaceId?'project':'user');
  const [bundle,setBundle]=useState<'skills'|'platform'>('skills');
  const [preview,setPreview]=useState<{report:IntegrationReport;input:Installation;action:'install'|'uninstall'}>();
  const discovery=useQuery({queryKey:['client-capabilities',workspaceId],queryFn:()=>request<Discovery>(`/client-capabilities${workspaceId?`?workspace_id=${encodeURIComponent(workspaceId)}`:''}`)});
  const plan=useMutation({mutationFn:async({input,action}:{input:Installation;action:'install'|'uninstall'})=>{
    // install without apply and uninstall without apply are both read-only; each previews the correct action.
    const report=await request<IntegrationReport>(`/client-integrations/${action}`,{method:'POST',body:JSON.stringify(input)});
    return {report,input,action};
  },onSuccess:value=>setPreview(value)});
  const apply=useMutation({mutationFn:({input,action}:{input:Installation;action:'install'|'uninstall'})=>request<IntegrationReport>(`/client-integrations/${action}`,{method:'POST',body:JSON.stringify({...input,apply:true})}),onSuccess:()=>{
    setPreview(undefined);void cache.invalidateQueries({queryKey:['client-capabilities']});
  }});
  const input:Installation={client,scope,bundle,...(scope==='project'?{workspace_id:workspaceId}:{})};
  const data=discovery.data;
  const matches=(text:string,scope:string)=>text.toLowerCase().includes(search.toLowerCase())&&(filter==='all'||(filter==='plugin'?scope.startsWith('plugin:'):scope===filter));
  const skills=data?.skills.filter(row=>matches(`${row.name} ${row.description} ${row.client}`,row.scope))??[];
  const hooks=data?.hooks.filter(row=>matches(`${row.event} ${row.matcher} ${row.source}`,row.scope))??[];
  return <section className="client-capabilities" aria-label="Skills and Hooks">
    <div className="cap-heading"><div><h2>Connect the capabilities you already use</h2><p className="muted">Use the Skills and Hooks you already have before building the same tools again.</p></div><button className="secondary-button" disabled={discovery.isFetching} onClick={()=>void discovery.refetch()}><RefreshCw size={14}/>{discovery.isFetching?'Reading…':'Refresh local capabilities'}</button></div>
    <p className="hint">Reads only standard client entry points in the user directory{workspaceId?'and current workspace':''}standard client entry points; nothing is uploaded and no scripts run. On-disk configuration does not mean the current session has loaded it; verify by invoking the skill in the native client or checking /hooks.</p>
    <div className="cap-tabs" role="group" aria-label="Capability categories">{[['skills','Skills'],['hooks','Hooks'],['recommended','Discover more']] .map(([key,label])=><button key={key} className={tab===key?'cap-tab active':'cap-tab'} aria-pressed={tab===key} onClick={()=>setTab(key as typeof tab)}>{label}</button>)}</div>
    {discovery.error&&<div className="error-box" role="alert">Failed to read local capabilities:{message(discovery.error)}. Select Refresh local capabilities to retry.</div>}
    {discovery.isPending&&<p role="status">Reading skill and Hook declarations…</p>}
    {!!data?.warnings.length&&<details className="cap-warnings"><summary>Discovery scope and read notices ({data.warnings.length})</summary>{data.warnings.map((warning,index)=><p key={index}>{warning}</p>)}</details>}
    {tab!=='recommended'&&<div className="cap-filters"><label><Search size={15}/><input aria-label="Filter capabilities" placeholder={tab==='skills'?'Search name, purpose or client':'Search event, matcher or source'} value={search} onChange={event=>setSearch(event.target.value)}/></label><select aria-label="Capability scope" value={filter} onChange={event=>setFilter(event.target.value)}><option value="all">All sources</option><option value="user">User scope</option><option value="project">Project scope</option><option value="plugin">Provided by plugin</option></select></div>}
    {tab==='skills'&&data&&<div className="cap-list">{skills.length===0&&<p className="notice">{search||filter!=='all'?'No matching skills; try adjusting the filters.':'No skills found in the standard directories. Choose “Discover more” to see upstream entries such as find-skills.'}</p>}{skills.map(row=><article className="cap-row" key={`${row.client}/${row.scope}/${row.path}`}><div className="cap-row-title"><h3>{row.name}</h3><span>{row.client==='claude-code'?'Claude Code':'Codex'} / {scopeName(row.scope)}</span></div><p>{row.description||'No purpose declared; inspect this skill in the native client.'}</p><code>{row.path}</code></article>)}</div>}
    {tab==='hooks'&&data&&<><p className="hint">Events come from settings and install records of plugins declared as enabled; managed policies, temporary CLI configuration and actual trigger results are not guessed.</p>{hooks.length===0&&<p className="notice">No matching Hook declaration found. Enter /hooks in Claude Code to inspect the current session; Codex does not offer this integration yet.</p>}{hooks.map((row,index)=><article className="cap-row" key={`${row.source}/${row.event}/${index}`}><div className="cap-row-title"><h3>{row.event}</h3><span>{scopeName(row.scope)} / configuration declaration</span></div><p>{row.matcher?`Match ${row.matcher}`:'All matching inputs'}; {row.types.join(', ')||'Unknown type'}; {row.count} entries</p><code>{row.source}</code></article>)}{!!data.plugins.length&&<details className="cap-warnings"><summary>Native client plugin declarations</summary>{data.plugins.map((row,index)=><p key={index}>{row.id} / {scopeName(row.scope)} / {row.enabled?'Declared enabled':'Declared disabled'}</p>)}</details>}</>}
    {tab==='recommended'&&<><p className="hint">Third-party capabilities are maintained upstream and are not bundled with the platform. Only sources and commands are listed below; nothing is installed over the network automatically. After installing, verify by actually invoking them in the client.</p>{data?.recommendations.map(row=>{
      const present=row.kind==='plugin'?data.plugins.some(plugin=>plugin.id.split('@')[0]===row.id&&plugin.enabled):data.skills.some(skill=>skill.name===row.id&&skill.client===client);
      return <article className="cap-row" key={row.id}><div className="cap-row-title"><h3>{row.name}</h3><span>{present?'Existing declaration found':'Optional upstream capability'}</span></div><p>{row.description}</p><a href={row.source} target="_blank" rel="noreferrer">View upstream source <ArrowUpRight size={13}/></a> <a href={row.docs} target="_blank" rel="noreferrer">Usage guide</a><p className="hint">{row.note}</p>{present?<p className="notice">Reuse existing installs first; this only discovers configuration and has not verified the current session.</p>:(row.commands[client]??[]).map(command=><Command key={command} value={command}/>)}{!row.commands[client]&&<p className="hint">This source has no integration command for the selected client yet; another client’s configuration is not reused.</p>}</article>;
    })}</>}
    <details className="cap-install"><summary>Connect this client: skill discovery or platform Hook</summary><p className="hint">“Skill discovery” installs only this platform’s /praxismesh-skills guide; it is not the upstream /find-skills and does not write settings. Platform integration additionally provides /praxismesh and the supported SessionStart Hook. Preview first, then install explicitly; existing permissions and unrelated configuration are preserved.</p>
      <div className="cap-install-fields"><label>Target client<select value={client} onChange={event=>setClient(event.target.value as Client)}><option value="claude-code">Claude Code</option><option value="codex">Codex</option></select></label><label>Integration scope<select value={scope} onChange={event=>setScope(event.target.value as typeof scope)}><option value="project" disabled={!workspaceId}>Current workspace{!workspaceId?' (select a workspace first)':''}</option><option value="user">Current user</option></select></label><label>Integration content<select value={bundle} onChange={event=>setBundle(event.target.value as typeof bundle)}><option value="skills">Skill discovery guide only</option><option value="platform">Platform skill and supported Hook</option></select></label></div>
      {scope==='user'&&<p className="notice">User-level integration is visible to all later project sessions; prefer project scope when global integration is not needed.</p>}
      {plan.error&&<p className="error-box" role="alert">{message(plan.error)}</p>}
      <div className="cap-actions"><button className="secondary-button" disabled={plan.isPending||(scope==='project'&&!workspaceId)} onClick={()=>{apply.reset();plan.mutate({input,action:'install'});}}>Preview installation</button><button className="quiet-button" disabled={plan.isPending||(scope==='project'&&!workspaceId)} onClick={()=>{apply.reset();plan.mutate({input,action:'uninstall'});}}>Preview removal of this integration</button></div>
    </details>
    {apply.data&&<p className="notice" role="status">{apply.data.status==='removed'?'Selected integration removed':apply.data.status==='absent'?'No owned integration to remove':apply.data.status==='unchanged'?'Selected integration unchanged':'Selected integration installed'}. Reopen the client session; loading in the current session is unverified.</p>}
    <Dialog.Root open={!!preview} onOpenChange={open=>{if(!open&&!apply.isPending)setPreview(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content cap-preview" aria-busy={apply.isPending}>
      <Dialog.Title>{preview?.action==='uninstall'?'Confirm removal of selected integration':'Confirm installation of selected integration'}</Dialog.Title><Dialog.Description>Writes only the owned resources listed below; does not change models, permissions, Providers or business authorization. Stops on a conflicting resource with the same name instead of overwriting user changes.</Dialog.Description>
      <p>{preview?.input.client} / {preview?.input.scope==='user'?'User scope':'Project scope'} / {preview?.input.bundle==='skills'?'Skill discovery guide':'Platform integration'}</p><code>{preview?.report.client_home}</code>
      {preview?.report.changes.length?<ul>{preview.report.changes.map(change=><li key={change.path}>{({create:'Create',update:'Update',delete:'Deleted'} as Record<string,string>)[change.operation]??change.operation} <code>{change.path}</code></li>)}</ul>:<p>No files need changing.</p>}
      {preview?.input.bundle==='platform'&&preview.input.client==='claude-code'&&<p className="notice">Modifies client settings, merging or removing only this integration’s SessionStart Hook; a private backup is kept before changes.</p>}
      {apply.error&&<p className="error-box" role="alert">{message(apply.error)}</p>}
      <div className="cap-actions"><button className="primary-button" disabled={apply.isPending||!preview?.report.changes.length} onClick={()=>{if(preview)apply.mutate({input:preview.input,action:preview.action});}}>{apply.isPending?'Processing…':preview?.action==='uninstall'?'Confirm removal':'Confirm installation'}</button><Dialog.Close className="quiet-button" disabled={apply.isPending}>Cancel</Dialog.Close></div><Dialog.Close className="icon-button dialog-close" aria-label="Close preview" disabled={apply.isPending}><X size={18}/></Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
