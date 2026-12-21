import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { request } from './api';
import { AgentSetup } from './AgentSetup';
import { ClientCapabilities } from './ClientCapabilities';
import { Marketplace, PluginAccess, type Plugin } from './Marketplace';

export function Extensions({workspaceId,agentSetup}:{workspaceId?:string;agentSetup:boolean}) {
  const cache=useQueryClient();
  const [source,setSource]=useState('directory');
  const [path,setPath]=useState('');
  const [repository,setRepository]=useState('');
  const [revision,setRevision]=useState('');
  const [subdirectory,setSubdirectory]=useState('');
  const [profile,setProfile]=useState('minimal');
  const list=useQuery({queryKey:['plugins'],queryFn:()=>request<{plugins:Plugin[];profile:string}>('/plugins')});
  const changed=()=>{void cache.invalidateQueries({queryKey:['plugins']});void cache.invalidateQueries({queryKey:['capabilities']});};
  const install=useMutation({mutationFn:()=>request(source==='directory'?'/plugins/install-directory':'/plugins/install-github',
    {method:'POST',body:JSON.stringify(source==='directory'?{path}:{repository,revision,...(subdirectory?{subdirectory}:{})})}),onSuccess:changed});
  const apply=useMutation({mutationFn:()=>request<{blocked:Array<{id:string;message:string}>}>('/profile',{method:'POST',body:JSON.stringify({name:profile})}),onSuccess:changed});
  const error=list.error??install.error??apply.error;
  return <section>
    {agentSetup&&<AgentSetup key={`agent-${workspaceId??'user'}`} workspaceId={workspaceId}/>}
    <Marketplace/>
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
    {list.data&&<PluginAccess plugins={list.data.plugins.filter(plugin=>plugin.id!=='orchestra')}/>}
  </section>;
}
