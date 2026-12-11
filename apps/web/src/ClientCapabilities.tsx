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
const scopeName=(scope:string)=>scope==='user'?'用户':scope==='project'?'项目':scope.startsWith('plugin:')?`插件 ${scope.slice(7)}`:'本地';

function Command({value}:{value:string}) {
  const [copied,setCopied]=useState(false);
  const [error,setError]=useState('');
  return <div className="cap-command"><code>{value}</code><button className="quiet-button" type="button" aria-label={`复制 ${value}`} onClick={()=>{
    setError('');void navigator.clipboard?.writeText(value).then(()=>setCopied(true)).catch(()=>setError('无法访问剪贴板，请选中命令复制。'));
    if(!navigator.clipboard)setError('无法访问剪贴板，请选中命令复制。');
  }}><Copy size={14}/>{copied?'已复制':'复制'}</button>{error&&<small role="status">{error}</small>}</div>;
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
    // install 无 apply 与 uninstall 无 apply 都只读；分别预览正确的动作。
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
  return <section className="client-capabilities" aria-label="Skills 与 Hooks">
    <div className="cap-heading"><div><h2>把熟悉的能力接进来</h2><p className="muted">先用已经装好的 Skills 和 Hooks，不重复搭建同样的工具。</p></div><button className="secondary-button" disabled={discovery.isFetching} onClick={()=>void discovery.refetch()}><RefreshCw size={14}/>{discovery.isFetching?'读取中…':'刷新本机能力'}</button></div>
    <p className="hint">只读取用户目录{workspaceId?'及当前工作空间':''}中的标准客户端入口，不上传内容或运行脚本。磁盘配置不代表当前会话已加载；在原生客户端调用技能或查看 /hooks 验证。</p>
    <div className="cap-tabs" role="group" aria-label="能力分类">{[['skills','Skills'],['hooks','Hooks'],['recommended','发现更多']] .map(([key,label])=><button key={key} className={tab===key?'cap-tab active':'cap-tab'} aria-pressed={tab===key} onClick={()=>setTab(key as typeof tab)}>{label}</button>)}</div>
    {discovery.error&&<div className="error-box" role="alert">读取本机能力失败：{message(discovery.error)}。可点击“刷新本机能力”重试。</div>}
    {discovery.isPending&&<p role="status">正在读取技能与 Hook 声明…</p>}
    {!!data?.warnings.length&&<details className="cap-warnings"><summary>发现范围与读取提示（{data.warnings.length}）</summary>{data.warnings.map((warning,index)=><p key={index}>{warning}</p>)}</details>}
    {tab!=='recommended'&&<div className="cap-filters"><label><Search size={15}/><input aria-label="筛选能力" placeholder={tab==='skills'?'搜索名称、用途或客户端':'搜索事件、matcher 或来源'} value={search} onChange={event=>setSearch(event.target.value)}/></label><select aria-label="能力作用域" value={filter} onChange={event=>setFilter(event.target.value)}><option value="all">全部来源</option><option value="user">用户级</option><option value="project">项目级</option><option value="plugin">插件提供</option></select></div>}
    {tab==='skills'&&data&&<div className="cap-list">{skills.length===0&&<p className="notice">{search||filter!=='all'?'没有匹配的技能，调整筛选条件试试。':'没有发现标准目录中的技能。选择“发现更多”查看 find-skills 等上游入口。'}</p>}{skills.map(row=><article className="cap-row" key={`${row.client}/${row.scope}/${row.path}`}><div className="cap-row-title"><h3>{row.name}</h3><span>{row.client==='claude-code'?'Claude Code':'Codex'} / {scopeName(row.scope)}</span></div><p>{row.description||'未声明技能用途，可在原生客户端查看。'}</p><code>{row.path}</code></article>)}</div>}
    {tab==='hooks'&&data&&<><p className="hint">事件来自 settings 与已声明启用插件的安装记录；不推测托管策略、CLI 临时配置或真实触发结果。</p>{hooks.length===0&&<p className="notice">未发现匹配的 Hook 声明。在 Claude Code 中输入 /hooks 查看当前会话；Codex 暂不提供此接入。</p>}{hooks.map((row,index)=><article className="cap-row" key={`${row.source}/${row.event}/${index}`}><div className="cap-row-title"><h3>{row.event}</h3><span>{scopeName(row.scope)} / 配置声明</span></div><p>{row.matcher?`匹配 ${row.matcher}`:'所有匹配输入'}；{row.types.join(', ')||'未知类型'}；{row.count} 条</p><code>{row.source}</code></article>)}{!!data.plugins.length&&<details className="cap-warnings"><summary>原生客户端插件声明</summary>{data.plugins.map((row,index)=><p key={index}>{row.id} / {scopeName(row.scope)} / {row.enabled?'声明启用':'声明禁用'}</p>)}</details>}</>}
    {tab==='recommended'&&<><p className="hint">第三方能力由上游维护，不随平台捆绑。下面只提供来源与命令，不自动联网安装；安装后需在客户端实际调用验证。</p>{data?.recommendations.map(row=>{
      const present=row.kind==='plugin'?data.plugins.some(plugin=>plugin.id.split('@')[0]===row.id&&plugin.enabled):data.skills.some(skill=>skill.name===row.id&&skill.client===client);
      return <article className="cap-row" key={row.id}><div className="cap-row-title"><h3>{row.name}</h3><span>{present?'发现已有声明':'上游可选能力'}</span></div><p>{row.description}</p><a href={row.source} target="_blank" rel="noreferrer">查看上游源码 <ArrowUpRight size={13}/></a> <a href={row.docs} target="_blank" rel="noreferrer">使用说明</a><p className="hint">{row.note}</p>{present?<p className="notice">优先复用已有安装；这里只发现配置，尚未验证当前会话。</p>:(row.commands[client]??[]).map(command=><Command key={command} value={command}/>)}{!row.commands[client]&&<p className="hint">此来源暂无所选客户端的接入命令；不会套用另一客户端的配置。</p>}</article>;
    })}</>}
    <details className="cap-install"><summary>接入此客户端：技能发现或平台 Hook</summary><p className="hint">“技能发现”仅安装本平台的 /praxismesh-skills 指南，不是上游 /find-skills，不写 settings。平台接入另带 /praxismesh 和受支持的 SessionStart Hook。先预览，再明确安装；保留原有权限与无关配置。</p>
      <div className="cap-install-fields"><label>目标客户端<select value={client} onChange={event=>setClient(event.target.value as Client)}><option value="claude-code">Claude Code</option><option value="codex">Codex</option></select></label><label>接入作用域<select value={scope} onChange={event=>setScope(event.target.value as typeof scope)}><option value="project" disabled={!workspaceId}>当前工作空间{!workspaceId?'（先选择工作空间）':''}</option><option value="user">当前用户</option></select></label><label>接入内容<select value={bundle} onChange={event=>setBundle(event.target.value as typeof bundle)}><option value="skills">仅技能发现指南</option><option value="platform">平台技能与受支持 Hook</option></select></label></div>
      {scope==='user'&&<p className="notice">用户级接入对后续所有项目会话可见；不需要全局接入时优先选择项目。</p>}
      {plan.error&&<p className="error-box" role="alert">{message(plan.error)}</p>}
      <div className="cap-actions"><button className="secondary-button" disabled={plan.isPending||(scope==='project'&&!workspaceId)} onClick={()=>{apply.reset();plan.mutate({input,action:'install'});}}>预览安装</button><button className="quiet-button" disabled={plan.isPending||(scope==='project'&&!workspaceId)} onClick={()=>{apply.reset();plan.mutate({input,action:'uninstall'});}}>预览卸载此接入</button></div>
    </details>
    {apply.data&&<p className="notice" role="status">{apply.data.status==='removed'?'已卸载所选接入':apply.data.status==='absent'?'没有可卸载的自有接入':apply.data.status==='unchanged'?'所选接入没有变化':'已安装所选接入'}。请重开客户端会话；当前会话加载状态未验证。</p>}
    <Dialog.Root open={!!preview} onOpenChange={open=>{if(!open&&!apply.isPending)setPreview(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content cap-preview" aria-busy={apply.isPending}>
      <Dialog.Title>{preview?.action==='uninstall'?'确认卸载所选接入':'确认安装所选接入'}</Dialog.Title><Dialog.Description>只写入下面列出的自有资源；不改变模型、权限、Provider 或业务授权。同名资源有冲突时停止，不覆盖用户修改。</Dialog.Description>
      <p>{preview?.input.client} / {preview?.input.scope==='user'?'用户级':'项目级'} / {preview?.input.bundle==='skills'?'技能发现指南':'平台接入'}</p><code>{preview?.report.client_home}</code>
      {preview?.report.changes.length?<ul>{preview.report.changes.map(change=><li key={change.path}>{({create:'创建',update:'更新',delete:'删除'} as Record<string,string>)[change.operation]??change.operation} <code>{change.path}</code></li>)}</ul>:<p>没有文件需要变更。</p>}
      {preview?.input.bundle==='platform'&&preview.input.client==='claude-code'&&<p className="notice">会修改客户端 settings，仅合并或移除本接入的 SessionStart Hook；改动前保留私有备份。</p>}
      {apply.error&&<p className="error-box" role="alert">{message(apply.error)}</p>}
      <div className="cap-actions"><button className="primary-button" disabled={apply.isPending||!preview?.report.changes.length} onClick={()=>{if(preview)apply.mutate({input:preview.input,action:preview.action});}}>{apply.isPending?'处理中…':preview?.action==='uninstall'?'确认卸载':'确认安装'}</button><Dialog.Close className="quiet-button" disabled={apply.isPending}>取消</Dialog.Close></div><Dialog.Close className="icon-button dialog-close" aria-label="关闭预览" disabled={apply.isPending}><X size={18}/></Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
