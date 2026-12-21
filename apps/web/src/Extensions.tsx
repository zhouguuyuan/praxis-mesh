import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { request } from './api';
import { AgentSetup } from './AgentSetup';
import { ClientCapabilities } from './ClientCapabilities';
import { Marketplace } from './Marketplace';

interface Plugin {
  id:string; version:string; enabled:boolean; compatible:boolean; execution_supported:boolean;
  granted_permissions:string[]; manifest:{name?:string;description?:string;permissions:string[]};
  extensions:Array<{id:string;point:string;supported:boolean;reason?:string}>;
}

export function Extensions({workspaceId,onGateway,agentSetup}:{workspaceId?:string;onGateway:()=>void;agentSetup:boolean}) {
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
    {agentSetup&&<AgentSetup key={`agent-${workspaceId??'user'}`} workspaceId={workspaceId}/>}
    <Marketplace onGateway={onGateway}/>
    <ClientCapabilities key={workspaceId??'user'} workspaceId={workspaceId}/>
    <h2>平台插件与 Profile</h2><p className="muted">默认禁用。声明权限不是 OS 沙箱；没有受验证隔离的第三方进程不能启用。</p>
    {error&&<p role="alert" className="error-box">{String(error instanceof Error?error.message:error)}</p>}
    <form onSubmit={event=>{event.preventDefault();install.mutate();}}>
      <label>安装来源<select value={source} onChange={event=>setSource(event.target.value)}><option value="directory">本机插件目录</option><option value="github">GitHub 固定提交</option></select></label>
      {source==='directory'?<label>插件源目录<input required value={path} onChange={event=>setPath(event.target.value)} placeholder="/path/to/plugin"/></label>
      :<><label>GitHub owner/repo<input required value={repository} onChange={event=>setRepository(event.target.value)} placeholder="owner/repository"/></label><label>完整提交 ID<input required pattern="[0-9a-fA-F]{40}" value={revision} onChange={event=>setRevision(event.target.value)}/></label><label>仓库内插件子目录（可选）<input value={subdirectory} onChange={event=>setSubdirectory(event.target.value)} placeholder="examples/plugin；留空使用仓库根"/></label><p className="hint">此操作会显式联网下载所选提交，不运行安装脚本、不自动启用。子目录只能为安全相对路径，不能包含 .. 或符号链接。</p></>}
      <button className="primary-button" disabled={install.isPending}>安装并保持禁用</button>
    </form>
    <form className="search-form" onSubmit={event=>{event.preventDefault();apply.mutate();}}>
      <label>Profile（当前 {list.data?.profile??'未知'}）<select value={profile} onChange={event=>setProfile(event.target.value)}>{['minimal','developer','team','researcher','automation'].map(value=><option key={value}>{value}</option>)}</select></label>
      <button className="secondary-button" disabled={apply.isPending}>应用所选 Profile</button>
    </form>
    {apply.data?.blocked.map(row=><p className="notice" key={row.id}>{row.id}：{row.message}</p>)}
    {list.data?.plugins.length===0&&<p className="notice">尚无安装插件。Minimal 模式不依赖非核心能力。</p>}
    {list.data?.plugins.map(plugin=><article className="feature-row" key={plugin.id}><div><h3>{plugin.manifest.name??plugin.id}</h3><p>{plugin.id} / {plugin.version} / {plugin.enabled?'已启用':'已禁用'}</p><p>{plugin.manifest.description}</p><p>兼容性：{plugin.compatible?'符合版本声明':'不兼容'}；执行能力：{plugin.execution_supported?'已实现声明式扩展':'包含不支持的执行方式'}</p>{plugin.extensions.map(extension=><p key={extension.id}>{extension.point} / {extension.id}：{extension.supported?'已支持':extension.reason??'不支持'}</p>)}</div>
      <button className="quiet-button" disabled={toggle.isPending} onClick={()=>{if(plugin.enabled)toggle.mutate(plugin);else{setSelected(plugin);setGrants([]);}}}>{plugin.enabled?'禁用':'检查权限并启用'}</button></article>)}
    <Dialog.Root open={!!selected} onOpenChange={open=>{if(!open)setSelected(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>检查插件权限</Dialog.Title><Dialog.Description>只勾选你明确授予的权限；未授予的权限不会从 Manifest 自动补齐。</Dialog.Description>
      {selected?.manifest.permissions.length===0&&<p>此插件未声明额外权限。</p>}
      {selected?.manifest.permissions.map(permission=><label className="permission-choice" key={permission}><input type="checkbox" checked={grants.includes(permission)} onChange={event=>setGrants(current=>event.target.checked?[...current,permission]:current.filter(value=>value!==permission))}/>{permission}</label>)}
      {toggle.error&&<p role="alert">{String(toggle.error)}</p>}
      <button className="primary-button" disabled={toggle.isPending} onClick={()=>selected&&toggle.mutate(selected)}>按所选权限启用</button><Dialog.Close className="quiet-button">取消</Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
