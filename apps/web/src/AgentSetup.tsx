import {useState} from 'react';
import {useMutation, useQuery, useQueryClient} from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import {RefreshCw} from 'lucide-react';
import {request} from './api';

const names = {'claude-code':'Claude Code',codex:'Codex',dsh:'dsh',opencode:'OpenCode'};
type Agent = {client:keyof typeof names; installed:boolean; managed:boolean};
type Action = {agent:Agent; remove:boolean};
type Report = {workspace_id:string|null; status:string; changes:{path:string;operation:string}[]; settings_backups:string[]};
const hasMcp = (agent:Agent) => ['claude-code','codex'].includes(agent.client);
const contents = (agent:Agent) => [agent.client==='claude-code'?'两个 Skills · SessionStart':'两个共享 Skills（~/.agents）',hasMcp(agent)?' · 只读 MCP':''].join('');

export function AgentSetup({workspaceId}:{workspaceId?:string}) {
  const cache=useQueryClient();
  const [preview,setPreview]=useState<{action:Action;report:Report}>();
  const agents=useQuery({queryKey:['agent-setup'],queryFn:()=>request<{agents:Agent[]}>('/agent-setup'),retry:false});
  const submit=({agent,remove}:Action,apply:boolean)=>request<Report>(`/agent-setup/${remove?'uninstall':'install'}`,{
    method:'POST',body:JSON.stringify({client:agent.client,apply,workspace_id:!remove&&hasMcp(agent)?workspaceId:undefined})});
  const plan=useMutation({mutationFn:(action:Action)=>submit(action,false),onSuccess:(report,action)=>setPreview({report,action})});
  const apply=useMutation({mutationFn:(action:Action)=>submit(action,true),onSuccess:()=>{
    setPreview(undefined); void agents.refetch(); void cache.invalidateQueries({queryKey:['client-capabilities']});
  }});
  const busy=plan.isPending||apply.isPending||agents.isFetching;
  const error=agents.error??plan.error;
  return <section className="client-capabilities" aria-label="本机 Agent 部署">
    <div className="cap-heading"><div><h2>部署到本机 Agent</h2><p className="muted">选择服务所在电脑上的客户端。先预览文件，再确认写入。</p></div>
      <button className="secondary-button" disabled={busy} onClick={()=>{plan.reset();void agents.refetch();}}><RefreshCw size={14}/>重新检测</button></div>
    {agents.isPending&&<p role="status">正在检测客户端…</p>}
    {error&&<p role="alert" className="error-box">{error.message}</p>}
    {agents.data?.agents.length===0&&<p className="notice">未检测到客户端。安装 Claude Code、Codex、OpenCode 或 dsh 后重新检测。</p>}
    {agents.data?.agents.map(agent=>{
      const needsWorkspace=hasMcp(agent)&&!workspaceId&&!agent.managed;
      return <article key={agent.client} className="cap-row"><div className="cap-row-title"><div><h3>{names[agent.client]}{!agent.installed?'（已移除）':agent.managed?' · 有部署记录':''}</h3>
        <p>{contents(agent)}{needsWorkspace?'，请先选择工作空间。':''}</p></div>
        <button className={agent.managed?'secondary-button':'primary-button'} disabled={busy||needsWorkspace}
          onClick={()=>{apply.reset();plan.mutate({agent,remove:agent.managed});}}>{agent.managed?'撤销部署':'选择部署'}</button></div></article>;
    })}
    {apply.data&&<div role="status" className="notice">{apply.data.status==='removed'?'已撤销本次部署':apply.data.status==='installed'?'已写入配置':'没有变化'}。请重开客户端会话验证。{apply.data.settings_backups.map(path=><div key={path} className="cap-preview">备份：{path}</div>)}</div>}
    <Dialog.Root open={!!preview} onOpenChange={open=>{if(!open&&!apply.isPending)setPreview(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/>
      {preview&&<Dialog.Content className="dialog-content cap-preview"><Dialog.Title>{preview.action.remove?'撤销部署':'部署到'} · {names[preview.action.agent.client]}</Dialog.Title>
        <Dialog.Description>用户级：{contents(preview.action.agent)}。合并前备份原配置；撤销保留先前装好的技能和无关设置。</Dialog.Description>
        {preview.report.workspace_id&&<p className="notice">MCP 在所有项目中可见，固定读取工作空间 {preview.report.workspace_id}，不开放任务执行。</p>}
        <ul>{preview.report.changes.map(item=><li key={item.path}>{({create:'创建',update:'更新',delete:'删除'} as Record<string,string>)[item.operation]} <code>{item.path}</code></li>)}</ul>
        {apply.error&&<p className="error-box" role="alert">{apply.error.message}</p>}
        <div className="cap-actions"><button className="primary-button" disabled={apply.isPending||!preview.report.changes.length} onClick={()=>apply.mutate(preview.action)}>{preview.action.remove?'确认撤销':'确认部署'}</button><Dialog.Close className="quiet-button" disabled={apply.isPending}>取消</Dialog.Close></div>
      </Dialog.Content>}
    </Dialog.Portal></Dialog.Root>
  </section>;
}
