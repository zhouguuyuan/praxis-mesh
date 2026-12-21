import { useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { AlertTriangle, ArrowRight, Bot, RefreshCw, Users } from 'lucide-react';
import { request } from './api';
import { formatTime, runtimeLabel } from './data';
import './Organization.css';
import { OrganizationSignals, RoleEvolution, RoleMailbox } from './OrganizationTools';
import { OrganizationLinks, OrganizationProposals } from './OrganizationProposals';
import { AgentModel, DirectAgentContact, RoleDefinition, TaskRecovery } from './OrganizationControls';
import { OrganizationGraph } from './OrganizationGraph';
import { OrganizationRequests } from './OrganizationRequests';
import { OrganizationDirectiveScope } from './OrganizationDirectiveScope';
import { OrganizationDirectiveReplacement } from './OrganizationDirectiveReplacement';
import { MessageIdentityDetails } from './OrganizationMessageIdentity';
import type { MessageIdentity } from './OrganizationMessageIdentity';

type Org = {id:string;name:string;kind:string;status:string};
type Role = {id:string;name:string;purpose:string;status:string;requirements:string[];capacity:number;responsibilities?:string[];authority?:string[];scope?:string[];interfaces?:string[]};
type Agent = {id:string;runtime:string;model:string|null;lifecycle:string;work_status:string;workspace_id:string};
type Appointment = {id:string;agent_id:string;role_id:string;token:number;expires_at:number;status:string};
type RoleTask = {id:string;goal:string;status:string;priority?:number;acceptance:string[];workspace_id:string;slice_id:string};
type Execution = {id:string;task_id:string;agent_id:string;appointment_id:string;token:number;status:string;run_id:string|null;cleanup:string;checkpoint:Record<string,unknown>};
type Memory = {id:string;scope:string;owner_id:string;kind:string;content:string;source:string};
type Message = MessageIdentity & {id:string;role_id:string|null;task_id:string|null;slice_id:string|null;sender:string;kind:string;mode:string;content:string;created_at:number};
type DirectiveTarget = {readonly id:string;readonly role_id:string;readonly task_id:string|null;readonly workspace_id:string|null;readonly content:string};
type DirectiveScope = {kind:'selected_role'}|{kind:'explicit_roles';bodies:Readonly<Record<string,string>>};
type Directive = {id:string;role_id:string|null;content:string;intent:string;status:string;task_id:string|null;workspace_id?:string|null;supersedes?:string|null;targets?:readonly DirectiveTarget[];response?:Record<string,unknown>|null;routing_error?:Record<string,unknown>|null};
type Snapshot = {organization:Org;roles:Role[];agents:Agent[];appointments:Appointment[];tasks:RoleTask[];messages:Message[];memories:Memory[];directives:Directive[]};
type Intent = 'question'|'task'|'directive'|'discussion'|'';

const stateLabels:Record<string,string> = {
  active:'有效',archived:'已归档',registered:'已注册',starting:'启动中',alive:'存活',running:'执行中',
  offline:'离线',lost:'失联',stopped:'已关闭',closed:'已关闭',idle:'空闲',busy:'工作中',working:'工作中',waiting:'等待',
  pending:'待处理',ready:'可认领',blocked:'受阻',interrupted:'已中断',done:'完成',succeeded:'完成',
  failed:'失败',cancelled:'已取消',unresolved:'归属待确认',received:'已接收',applied:'已生效',
  revoked:'已撤销',expired:'已过期',released:'已释放',switching:'切换待清理',awaiting_acceptance:'待验收',
};
const intents:Record<string,string> = {question:'问题',task:'任务',directive:'正式指令',discussion:'讨论'};
function State({value}:{value:string}) {return <span className="org-state">{stateLabels[value]??value}</span>;}
function Failure({error}:{error:unknown}) {return error?<p className="error-box" role="alert"><AlertTriangle size={16}/>{error instanceof Error?error.message:String(error)}</p>:null;}
function post<T>(path:string,body:unknown):Promise<T> {return request<T>(path,{method:'POST',body:JSON.stringify(body)});}

function QuestionResponse({organizationId,input,expanded=false}:{organizationId:string;input:Directive;expanded?:boolean}) {
  const [open,setOpen]=useState(expanded);
  const result=useQuery({queryKey:['organization-input',organizationId,input.id],
    queryFn:()=>request<Directive>(`/organizations/${organizationId}/intake/${input.id}`),
    enabled:open,retry:false,staleTime:0,initialData:input,
    refetchInterval:query=>open&&query.state.data?.response?.status==='assistance_requested'?3000:false});
  return <details open={open} onToggle={event=>setOpen(event.currentTarget.open)}><summary>专业回复与来源</summary>
    <p className="hint">只读取原输入关联的持久回复，不调用模型；任务完成本身不是答案。</p>
    <Failure error={result.error}/>
    {result.data?.response?<pre>{JSON.stringify(result.data.response,null,2)}</pre>:<p>尚无已保存的专业回复。</p>}
    <button type="button" className="quiet-button" disabled={result.isFetching} onClick={()=>void result.refetch()}>刷新此输入回复</button>
  </details>;
}

function DirectiveTargets({targets,roles}:{targets:readonly DirectiveTarget[];roles:readonly Role[]}) {
  return <section aria-label="明确职责范围"><p className="hint">以下为已保存的明确职责范围，有效性以原始指令状态为准；不广播，原始输入只保存一份。</p><ul>{targets.map(target=><li key={target.id}><strong>{roles.find(role=>role.id===target.role_id)?.name??target.role_id}</strong><p>{target.content}</p><small>{target.task_id?`限定任务 ${target.task_id}`:'职责持续条款'}{target.workspace_id?` / 工作环境 ${target.workspace_id}`:''}</small></li>)}</ul></section>;
}

export function Organization({workspaceId}:{workspaceId?:string}) {
  const cache=useQueryClient();
  const [organizationId,setOrganizationId]=useState('');
  const [now,setNow]=useState(()=>Date.now()/1000);
  useEffect(()=>{const timer=window.setInterval(()=>setNow(Date.now()/1000),1000);return()=>window.clearInterval(timer);},[]);
  const [roleId,setRoleId]=useState('');
  const [inboxSelection,setInboxSelection]=useState<{roleId:string;taskId:string}>();
  const [name,setName]=useState('');
  const [roleName,setRoleName]=useState('');
  const [purpose,setPurpose]=useState('');
  const [runtime,setRuntime]=useState('');
  const [model,setModel]=useState('');
  const [selectedAgent,setSelectedAgent]=useState('');
  const [compose,setCompose]=useState('');
  const [intent,setIntent]=useState<Intent>('');
  const [directiveScope,setDirectiveScope]=useState<DirectiveScope>({kind:'selected_role'});
  const [directiveEnvironment,setDirectiveEnvironment]=useState<'current'|'organization'>('current');
  const [semanticExecute,setSemanticExecute]=useState(false);
  const [semanticRuntime,setSemanticRuntime]=useState('');
  const [requestId,setRequestId]=useState<string>();
  const [lastInput,setLastInput]=useState<Directive>();
  const [memoryContent,setMemoryContent]=useState('');
  const [memorySource,setMemorySource]=useState('');
  const [search,setSearch]=useState('');
  const [searchTerm,setSearchTerm]=useState('');
  const organizations=useQuery({queryKey:['organizations',workspaceId],queryFn:()=>request<{organizations:Org[]}>(`/organizations${workspaceId?`?workspace_id=${encodeURIComponent(workspaceId)}`:''}`),retry:false});
  const organization=organizations.data?.organizations.find(item=>item.id===organizationId)??organizations.data?.organizations[0];
  const id=organization?.id;
  useEffect(()=>{setDirectiveScope({kind:'selected_role'});setDirectiveEnvironment('current');setRequestId(undefined);setLastInput(undefined);},[id,workspaceId]);
  const targetBodies=directiveScope.kind==='explicit_roles'?directiveScope.bodies:null;
  const explicitTargets=intent==='directive'&&targetBodies?Object.entries(targetBodies).map(([role_id,content])=>({role_id,content})):undefined;
  const invalidTargets=explicitTargets!==undefined&&(!explicitTargets.length||explicitTargets.some(target=>!target.content.trim()));
  const invalidDirectiveEnvironment=intent==='directive'&&directiveEnvironment==='current'&&!workspaceId;
  const snapshot=useQuery({queryKey:['organization',id],queryFn:()=>request<Snapshot>(`/organizations/${id}/snapshot`),enabled:!!id,retry:false});
  const data=snapshot.data;
  const role=data?.roles.find(item=>item.id===roleId)??data?.roles[0];
  const appointments=data?.appointments.filter(item=>item.status==='active'&&item.expires_at>now)??[];
  const pendingAppointments=data?.appointments.filter(item=>item.status==='switching'&&item.expires_at>now)??[];
  const roleAppointments=appointments.filter(item=>item.role_id===role?.id);
  const queue=useQuery({queryKey:['role-queue',id,role?.id],queryFn:()=>request<{tasks:RoleTask[]}>(`/roles/${role!.id}/tasks`),enabled:!!role,retry:false});
  const memories=useQuery({queryKey:['role-memories',id,role?.id,searchTerm],queryFn:()=>request<{memories:Memory[]}>(`/organizations/${id}/memories?scope=role&owner_id=${encodeURIComponent(role!.id)}&q=${encodeURIComponent(searchTerm)}`),enabled:!!id&&!!role,retry:false});
  const inboxTask=inboxSelection?.roleId===role?.id?queue.data?.tasks.find(task=>task.id===inboxSelection?.taskId):undefined;
  useEffect(()=>setInboxSelection(undefined),[id,role?.id]);
  const inbox=useQuery({queryKey:['role-inbox',id,role?.id,inboxTask?.slice_id??null],queryFn:()=>request<{messages:Message[]}>(`/roles/${role!.id}/inbox${inboxTask?`?slice_id=${encodeURIComponent(inboxTask.slice_id)}`:''}`),enabled:!!role,retry:false});
  function refresh() {
    for(const key of ['organizations','organization','role-queue','role-memories','role-inbox','tasks']) void cache.invalidateQueries({queryKey:[key]});
  }
  function submit(event:FormEvent,action:()=>void) {event.preventDefault();action();}
  function toggleDirectiveRole(targetRole:string,checked:boolean) {
    setDirectiveScope(current=>{if(current.kind!=='explicit_roles')return current;const bodies={...current.bodies};if(checked)bodies[targetRole]='';else delete bodies[targetRole];return {kind:'explicit_roles',bodies};});
    setRequestId(undefined);
  }
  function updateDirectiveBody(targetRole:string,content:string) {
    setDirectiveScope(current=>current.kind==='explicit_roles'?{kind:'explicit_roles',bodies:{...current.bodies,[targetRole]:content}}:current);
    setRequestId(undefined);
  }
  const create=useMutation({mutationFn:()=>post<Org>('/organizations',{name,kind:'persistent',workspace_id:workspaceId??null}),onSuccess:org=>{setOrganizationId(org.id);setName('');refresh();}});
  const createRole=useMutation({mutationFn:()=>post<Role>(`/organizations/${id}/roles`,{name:roleName,purpose,requirements:[],capacity:1}),onSuccess:newRole=>{setRoleId(newRole.id);setRoleName('');setPurpose('');refresh();}});
  const register=useMutation({mutationFn:()=>post<Agent>(`/organizations/${id}/agents`,{workspace_id:workspaceId,runtime,model:model||null,capabilities:[]}),onSuccess:agent=>{setSelectedAgent(agent.id);setRuntime('');setModel('');refresh();}});
  const registerMatched=useMutation({mutationFn:()=>post<{agent:Agent;appointment:Appointment|null}>(`/organizations/${id}/agents/match`,{workspace_id:workspaceId,runtime,model:model||null,capabilities:[]}),onSuccess:result=>{setSelectedAgent(result.agent.id);if(result.appointment)setRoleId(result.appointment.role_id);setRuntime('');setModel('');refresh();}});
  const acquire=useMutation({mutationFn:()=>post(`/agents/${selectedAgent}/appointments`,{role_id:role?.id,ttl:60}),onSuccess:refresh});
  const release=useMutation({mutationFn:(appointment:Appointment)=>post(`/appointments/${appointment.id}/revoke`,{}),onSuccess:refresh});
  const control=useMutation({mutationFn:({path,body={}}:{path:string;body?:Record<string,unknown>})=>post(path,body),onSuccess:refresh});
  const switchRole=useMutation({mutationFn:()=>post(`/agents/${selectedAgent}/switch`,{role_id:role?.id,ttl:60}),onSuccess:refresh});
  const intake=useMutation({mutationFn:()=>{
    if(invalidTargets)throw new Error('请选择至少一个明确职责并填写各自条款；空选择不等于全局指令。');
    if(invalidDirectiveEnvironment)throw new Error('请选择当前工作环境，或明确选择同组织全部工作环境。');
    const nextId=requestId??crypto.randomUUID();
    setRequestId(nextId);
    return post<Directive>(`/organizations/${id}/interact`,{content:compose,request_id:nextId,source:'workbench',intent:intent||null,role_id:intent&&explicitTargets===undefined?(role?.id??null):null,targets:explicitTargets??null,workspace_id:intent==='directive'&&directiveEnvironment==='organization'?null:workspaceId??null,received_by:selectedAgent||null,execute:semanticExecute&&!intent,runtime:semanticRuntime||null});
  },onSuccess:result=>{setLastInput(result);setCompose('');setRequestId(undefined);if(result.status==='active'){setDirectiveScope({kind:'selected_role'});setDirectiveEnvironment('current');}refresh();}});
  const remember=useMutation({mutationFn:()=>post(`/organizations/${id}/memories`,{scope:'role',owner_id:role?.id,content:memoryContent,source:memorySource,kind:'knowledge'}),onSuccess:()=>{setMemoryContent('');setMemorySource('');refresh();}});
  const selectedAppointment=appointments.find(item=>item.agent_id===selectedAgent);
  const selectedPending=pendingAppointments.find(item=>item.agent_id===selectedAgent);
  const multiDirectives=data?.directives.filter(item=>item.targets?.length)??[];
  const organizationInputs=data?.directives.filter(item=>!item.role_id&&!item.targets?.length&&item.status!=='unresolved')??[];
  const unresolvedInputs=data?.directives.filter(item=>item.status==='unresolved')??[];

  return <section className="organization-workbench" aria-label="组织与任职">
    <header className="org-heading"><div><h2>职责持续存在，任职者可以更换</h2><p className="muted">Organization 定义组织，Workspace 提供工作环境；Role、Agent、Model 与 Runtime 分开记录。</p></div><button className="secondary-button" onClick={refresh}><RefreshCw size={15}/>刷新组织状态</button></header>
    <Failure error={organizations.error}/>
    <div className="org-picker"><label>组织<select aria-label="选择组织" value={id??''} onChange={event=>{setOrganizationId(event.target.value);setRoleId('');setSelectedAgent('');setLastInput(undefined);setRequestId(undefined);}}><option value="" disabled>选择组织</option>{organizations.data?.organizations.map(item=><option key={item.id} value={item.id}>{item.name}</option>)}</select></label><form onSubmit={event=>submit(event,()=>create.mutate())}><label>新组织名称<input value={name} onChange={event=>setName(event.target.value)} required maxLength={200} placeholder="例如：产品交付"/></label><button className="secondary-button" disabled={create.isPending}>建立组织</button></form></div><Failure error={create.error}/>
    <OrganizationLinks workspaceId={workspaceId} onChange={refresh}/>
    {!id&&organizations.isSuccess&&<p className="org-empty">还没有组织。建立组织后添加稳定职责；无需先启动 Agent。</p>}
    <Failure error={snapshot.error}/><Failure error={control.error}/>
    {id&&data&&<>
      <OrganizationProposals key={id} organizationId={id} workspaceId={workspaceId} onChange={refresh}/>
      <div className="org-roster"><section aria-label="角色名册"><div className="section-title"><h3><Users size={17}/> 角色名册</h3><span className="muted">职责不是目录，也不是模型别名</span></div><div className="org-role-list">{data.roles.map(item=>{
        const holders=appointments.filter(appointment=>appointment.role_id===item.id);
        return <button key={item.id} className={`org-role${item.id===role?.id?' selected':''}`} onClick={()=>{setRoleId(item.id);setSearch('');setSearchTerm('');}} aria-pressed={item.id===role?.id}><strong>{item.name}</strong><small>{item.purpose||'未填写职责说明'}</small><span>{item.status==='archived'?'已归档':holders.length?holders.map(holder=>data.agents.find(agent=>agent.id===holder.agent_id)?.id??holder.agent_id).join('、'):pendingAppointments.some(appointment=>appointment.role_id===item.id)?'切换待清理，席位已预留':'空缺，任务仍保留'}</span></button>;
      })}</div>{!data.roles.length&&<p className="org-empty">添加一个职责。角色先于任职者存在，空缺不会丢失工作。</p>}<details><summary>添加角色</summary><form onSubmit={event=>submit(event,()=>createRole.mutate())}><label>角色名称<input value={roleName} onChange={event=>setRoleName(event.target.value)} required maxLength={200}/></label><label>职责与交付范围<textarea value={purpose} onChange={event=>setPurpose(event.target.value)} maxLength={8000}/></label><Failure error={createRole.error}/><button className="secondary-button" disabled={createRole.isPending}>添加单人职责</button></form></details></section>
      <section aria-label="Agent 名册"><div className="section-title"><h3><Bot size={17}/> 顶层 Agent</h3><span className="muted">注册不等于进程已启动</span></div>{data.agents.map(agent=>{
        const appointment=appointments.find(item=>item.agent_id===agent.id);
        const agentRole=data.roles.find(item=>item.id===appointment?.role_id);
        return <article className="org-agent" key={agent.id}><header><strong>{agent.id}</strong><State value={agent.lifecycle}/></header><p>{runtimeLabel(agent.runtime)} / {agent.model??'模型未指定'}</p><p>工作状态：<State value={agent.work_status}/>　当前职责：{agentRole?.name??'无任职'}</p><div className="org-controls"><button className="quiet-button" onClick={()=>{setSelectedAgent(agent.id);if(agentRole)setRoleId(agentRole.id);setRequestId(undefined);}}>选择 Agent{agentRole?' 及其职责':''}</button>{agent.lifecycle==='closed'||agent.lifecycle==='stopped'||agent.lifecycle==='lost'?<button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/agents/${agent.id}/recover`})}>恢复身份</button>:<button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/agents/${agent.id}/close`})}>关闭 Agent 并回收执行</button>}</div><AgentModel key={`${agent.id}/${agent.model}/${agent.runtime}`} agentId={agent.id} model={agent.model} runtime={agent.runtime} onChange={refresh}/></article>;
      })}{!data.agents.length&&<p className="org-empty">没有顶层 Agent。角色任务、消息和记忆仍持久保留。</p>}<details><summary>注册顶层 Agent</summary><form onSubmit={event=>submit(event,()=>register.mutate())}><p className="hint">仅登记身份，不调用模型、不启动程序，也不授予任何额外权限。</p><label>Runtime 标识<input required value={runtime} onChange={event=>setRuntime(event.target.value)} placeholder="例如：codex"/></label><label>模型（可选）<input value={model} onChange={event=>setModel(event.target.value)}/></label><Failure error={register.error}/><div className="org-controls"><button className="secondary-button" disabled={!workspaceId||register.isPending}>在当前工作空间登记</button><button type="button" className="secondary-button" disabled={!workspaceId||!runtime.trim()||registerMatched.isPending} onClick={()=>registerMatched.mutate()}>登记并匹配待办职责</button></div><p className="hint">匹配优先选择人类待办；无合适职责则保持空闲。两种登记方式都不启动模型。</p><Failure error={registerMatched.error}/>{!workspaceId&&<p className="hint">请先选择工作空间。</p>}</form></details></section></div>
      {!role&&<DirectAgentContact organizationId={id} agents={data.agents} workspaceId={workspaceId} onChange={refresh}/>}
      {role&&<section className="org-role-detail" aria-label="角色详情"><div className="section-title"><div><h3>{role.name}</h3><p className="muted">{role.purpose||'未填写职责说明'}</p></div><div className="org-controls"><State value={role.status}/>{role.status==='active'&&<button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/roles/${role.id}/archive`})}>归档职责</button>}</div></div><div className="org-appointment"><strong>当前任职</strong>{pendingAppointments.filter(item=>item.role_id===role.id).map(item=><p key={item.id}>Agent {item.agent_id} 正在切换，旧资源尚未确认清理；此任职没有执行权。<button className="quiet-button" disabled={release.isPending} onClick={()=>release.mutate(item)}>取消此次切换</button></p>)}{roleAppointments.length?roleAppointments.map(appointment=><div key={appointment.id}><span>{appointment.agent_id}　任职代次 {appointment.token}　租期截止 {formatTime(appointment.expires_at)}</span><div className="org-controls"><button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/appointments/${appointment.id}/release`,body:{token:appointment.token}})}>释放任职</button><button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/appointments/${appointment.id}/heartbeat`,body:{token:appointment.token,ttl:60}})}>显式续期 60 秒</button><button className="quiet-button" disabled={release.isPending} onClick={()=>release.mutate(appointment)}>撤销任职并中断所属执行</button></div></div>):<p>当前空缺。队列、指令和记忆不会随 Agent 退出消失。</p>}<div className="org-controls"><select aria-label="选择任职 Agent" value={selectedAgent} onChange={event=>setSelectedAgent(event.target.value)}><option value="">选择顶层 Agent</option>{data.agents.map(agent=><option key={agent.id} value={agent.id}>{agent.id}</option>)}</select><button className="secondary-button" disabled={!selectedAgent||!!selectedAppointment||!!selectedPending||role.status!=='active'||acquire.isPending} onClick={()=>acquire.mutate()}>获取 60 秒任职</button>{((selectedAppointment&&selectedAppointment.role_id!==role.id)||selectedPending?.role_id===role.id)&&<button className="secondary-button" disabled={role.status!=='active'||switchRole.isPending} onClick={()=>switchRole.mutate()}>{selectedPending?'继续切换，清理后才生效':'暂停旧职责并切换至此角色'}</button>}</div>{selectedAppointment&&<p className="hint">所选 Agent 已有任职；请先释放旧职责。页面不会自动续租，也不会冒充运行时 Heartbeat。</p>}<Failure error={acquire.error}/><Failure error={switchRole.error}/><Failure error={release.error}/></div>
        <div className="org-detail-grid"><section aria-label="角色任务队列"><h4>持久任务队列</h4><Failure error={queue.error}/>{queue.data?.tasks.map(task=><article className="org-task" key={task.id}><strong>{task.goal}</strong><State value={task.status}/><small>{task.id}</small><ExecutionControls task={task} roleId={role.id} roles={data.roles} appointment={roleAppointments.find(item=>item.agent_id===selectedAgent)??roleAppointments[0]} onChange={refresh}/><TaskRecovery taskId={task.id} status={task.status} roles={data.roles} onChange={refresh}/></article>)}{queue.isSuccess&&!queue.data.tasks.length&&<p className="org-empty">暂无任务。可在下方选择“任务”并提交人类输入。</p>}</section><section aria-label="角色收件箱"><h4>角色收件箱</h4><label>收件箱范围<select aria-label="收件箱范围" value={inboxTask?.id??''} onChange={event=>setInboxSelection({roleId:role.id,taskId:event.target.value})}><option value="">职责公共消息</option>{queue.data?.tasks.map(task=><option key={task.id} value={task.id}>任务：{task.goal}</option>)}</select></label><p className="hint">{inboxTask?'仅显示本任务片与职责公共消息；其他任务消息保持隔离。':'选择具体任务可读取其持久消息；默认不合并各任务片。'}</p><Failure error={inbox.error}/>{inbox.data?.messages.map(message=><article className="org-message" key={message.id}><header><strong>{message.sender}</strong><small>{message.kind} / {message.mode}</small></header><p>{message.content}</p><MessageIdentityDetails message={message}/><small>{formatTime(message.created_at)}</small></article>)}{inbox.isSuccess&&!inbox.data.messages.length&&<p className="org-empty">暂无消息。普通消息不会中断当前执行。</p>}<RoleMailbox key={`${role.id}/${inboxTask?.id??'public'}`} organizationId={id} roleId={role.id} taskId={inboxTask?.id} messages={inbox.data?.messages??[]} onChange={refresh}/></section></div>
        <section className="org-compose" aria-label="人类输入"><h4>联系 {role.name}{roleAppointments.length?` 的任职 Agent`:'（当前空缺）'}</h4><p className="hint">明确意图时提交到所选职责；语义解析按原意选择职责，不受接收 Agent 的现任角色限制。不是向原生终端直接写入。归属不明时保留原文并标记待确认。</p><form onSubmit={event=>submit(event,()=>intake.mutate())}><label>输入意图<select aria-label="人类输入意图" value={intent} onChange={event=>{setIntent(event.target.value as Intent);setDirectiveScope({kind:'selected_role'});setDirectiveEnvironment('current');setRequestId(undefined);}}><option value="">尚未明确，保留待确认</option>{Object.entries(intents).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></label>{intent==='directive'&&<><label>指令工作环境范围<select aria-label="指令工作环境范围" value={directiveEnvironment} onChange={event=>{setDirectiveEnvironment(event.target.value==='organization'?'organization':'current');setRequestId(undefined);}}><option value="current">当前项目</option><option value="organization">同组织全部工作环境</option></select></label><p className="hint">{directiveEnvironment==='current'?'只在当前项目加载；切换项目不会自动扩大范围。':'跨工作环境生效，但职责仍由下方选择限定，不扩大原生权限。'}</p><label>指令作用范围<select aria-label="指令作用范围" value={directiveScope.kind} onChange={event=>{setDirectiveScope(event.target.value==='explicit_roles'?{kind:'explicit_roles',bodies:{}}:{kind:'selected_role'});setRequestId(undefined);}}><option value="selected_role">当前所选职责</option><option value="explicit_roles">明确选择多个职责及各自条款</option></select></label>{targetBodies&&<fieldset><legend>明确职责及子条款</legend><p className="hint">只投递勾选职责，不广播。原始内容完整保留，各职责仅加载自己的条款。</p>{data.roles.map(item=>{const body=targetBodies[item.id];return <div key={item.id}><label><input type="checkbox" aria-label={`指令目标 ${item.name}`} checked={body!==undefined} disabled={item.status!=='active'&&body===undefined} onChange={event=>toggleDirectiveRole(item.id,event.target.checked)}/>{item.name}{item.status!=='active'?'（已归档）':''}</label>{body!==undefined&&<label>{item.name} 的明确条款<textarea required maxLength={64000} value={body} onChange={event=>updateDirectiveBody(item.id,event.target.value)}/></label>}</div>;})}</fieldset>}</>}<label>接收 Agent（可选，不限制专业问题的目标角色）<select value={selectedAgent} onChange={event=>{setSelectedAgent(event.target.value);setRequestId(undefined);}}><option value="">直接交给职责</option>{data.agents.map(agent=><option key={agent.id} value={agent.id}>{agent.id}</option>)}</select></label>{!intent&&<><label>语义解析 Runtime（可选）<input value={semanticRuntime} onChange={event=>{setSemanticRuntime(event.target.value);setSemanticExecute(false);setRequestId(undefined);}} placeholder="支持原生只读的 Runtime，例如 codex"/></label><label className="org-confirm"><input type="checkbox" checked={semanticExecute} disabled={!semanticRuntime||!workspaceId} onChange={event=>{setSemanticExecute(event.target.checked);setRequestId(undefined);}}/>明确授权本次语义解析，可能发送组织摘要并消费模型额度；不支持只读时直接拒绝</label></>}<label>原始内容<textarea required value={compose} onChange={event=>{setCompose(event.target.value);setRequestId(undefined);}} maxLength={64000} placeholder="直接提问、安排工作或给出正式指令"/></label><Failure error={intake.error}/><button className="primary-button" disabled={!compose.trim()||invalidTargets||invalidDirectiveEnvironment||intake.isPending}>{explicitTargets!==undefined?'保存并投递明确职责':intent?'保存并交给此职责':'保存原文并按意图路由'}</button></form>{lastInput&&<div className="org-receipt" role="status"><p>已保存 {lastInput.id}：{stateLabels[lastInput.status]??lastInput.status}。{lastInput.task_id?`关联任务 ${lastInput.task_id}`:'尚无关联任务。'}</p><OrganizationDirectiveScope input={lastInput} currentWorkspaceId={workspaceId}/><OrganizationDirectiveReplacement key={`replacement/${lastInput.id}`} input={data.directives.find(item=>item.id===lastInput.id)??lastInput} directives={data.directives} roles={data.roles} currentWorkspaceId={workspaceId} onChange={refresh}/>{!!lastInput.targets?.length&&<DirectiveTargets targets={lastInput.targets??[]} roles={data.roles}/>} {lastInput.intent==='question'?<QuestionResponse key={lastInput.id} organizationId={id} input={lastInput} expanded/>:lastInput.response&&<><h4>专业资料与实际状态</h4><pre>{JSON.stringify(lastInput.response,null,2)}</pre></>}{lastInput.routing_error&&<p role="alert">路由未完成：{JSON.stringify(lastInput.routing_error)}。原始输入已保留，不自动重试。</p>}</div>}</section>
        <section aria-label="角色记忆"><h4>独立于会话的角色记忆</h4><form className="org-search" onSubmit={event=>submit(event,()=>setSearchTerm(search))}><input aria-label="角色记忆关键词" value={search} onChange={event=>setSearch(event.target.value)} maxLength={400} placeholder="按需检索职责知识，留空查看有效记忆"/><button className="secondary-button">检索</button></form><Failure error={memories.error}/>{memories.data?.memories.map(memory=><article className="memory-record" key={memory.id}><small>{memory.kind}</small><p>{memory.content}</p><small>来源：{memory.source}</small></article>)}{memories.isSuccess&&!memories.data.memories.length&&<p className="org-empty">暂无匹配的角色记忆；不会用会话内容填充。</p>}<details><summary>添加有来源的角色知识</summary><form onSubmit={event=>submit(event,()=>remember.mutate())}><label>知识内容<textarea required value={memoryContent} onChange={event=>setMemoryContent(event.target.value)}/></label><label>来源<input required value={memorySource} onChange={event=>setMemorySource(event.target.value)} placeholder="文件、任务或明确来源"/></label><Failure error={remember.error}/><button className="secondary-button" disabled={remember.isPending}>保存角色知识</button></form></details></section>
        <section aria-label="角色历史指令"><h4>历史人类输入</h4>{data.directives.filter(item=>item.role_id===role.id||item.targets?.some(target=>target.role_id===role.id)).map(item=><article className="org-message" data-directive-id={item.id} key={item.id}><header><strong>{intents[item.intent]??item.intent}</strong><State value={item.status}/></header><p>{item.content}</p><small>{item.id}</small><OrganizationDirectiveScope input={item} currentWorkspaceId={workspaceId}/><OrganizationDirectiveReplacement input={item} directives={data.directives} roles={data.roles} currentWorkspaceId={workspaceId} onChange={refresh}/>{!!item.targets?.length&&<DirectiveTargets targets={(item.targets??[]).filter(target=>target.role_id===role.id)} roles={data.roles}/>} {item.intent==='question'&&<QuestionResponse organizationId={id} input={item}/>}{item.status==='active'&&<button className="quiet-button" disabled={control.isPending} onClick={()=>control.mutate({path:`/directives/${item.id}/override`})}>{item.targets?.length?'撤销整条原始指令（全部目标）':'撤销此输入的有效性'}</button>}</article>)}</section>
        {role.status==='active'&&<><RoleDefinition key={`definition/${role.id}`} role={role} onChange={refresh}/><RoleEvolution key={role.id} role={role} roles={data.roles} onChange={refresh}/></>}
      </section>}
      <OrganizationSignals organizationId={id} roles={data.roles} onChange={refresh}/>
      {!!multiDirectives.length&&<section aria-label="多职责正式指令"><h3>多职责正式指令</h3>{multiDirectives.map(item=><article className="org-message" key={item.id}><header><strong>原始指令</strong><State value={item.status}/></header><p>{item.content}</p><small>{item.id}</small><DirectiveTargets targets={item.targets??[]} roles={data.roles}/></article>)}</section>}
      {!!organizationInputs.length&&<section aria-label="组织级人类输入"><h3>组织级人类输入</h3>{organizationInputs.map(item=><article className="org-message" data-directive-id={item.id} key={item.id}><header><strong>{intents[item.intent]??item.intent}</strong><State value={item.status}/></header><p>{item.content}</p><small>{item.id}</small><OrganizationDirectiveScope input={item} currentWorkspaceId={workspaceId}/><OrganizationDirectiveReplacement input={item} directives={data.directives} roles={data.roles} currentWorkspaceId={workspaceId} onChange={refresh}/></article>)}</section>}
      {!!unresolvedInputs.length&&<section aria-label="归属待确认输入"><h3>归属待确认</h3>{unresolvedInputs.map(item=><article className="org-message" key={item.id}><p>{item.content}</p><small>{item.id} / {stateLabels[item.status]??item.status}</small></article>)}</section>}
      <OrganizationGraph agents={data.agents} roles={data.roles} appointments={data.appointments} messages={data.messages} now={now}/>
      <section className="org-interactions" aria-label="组织交互关系"><h3>组织交互</h3><p className="muted">下表仅展示已保存的组织消息；不推断未观测的协作边、在线状态或通信成本。</p>{data.messages.length?<div className="org-table-wrap"><table><caption className="sr-only">实际发送方、目标职责和协作方式</caption><thead><tr><th>发送方</th><th aria-label="流向"/><th>目标职责</th><th>模式 / 类型</th><th>内容</th></tr></thead><tbody>{data.messages.map(message=><tr key={message.id}><td>{message.sender}</td><td><ArrowRight size={14} aria-hidden="true"/></td><td>{data.roles.find(item=>item.id===message.role_id)?.name??'待明确'}</td><td>{message.mode} / {message.kind}</td><td>{message.content}</td></tr>)}</tbody></table></div>:<p className="org-empty">尚无已记录的组织消息。</p>}</section>
    </>}
  </section>;
}

function ExecutionControls({task,roleId,roles,appointment,onChange}:{task:RoleTask;roleId:string;roles:Role[];appointment?:Appointment;onChange:()=>void}) {
  const cache=useQueryClient();
  const [confirmed,setConfirmed]=useState(false);
  const [evidence,setEvidence]=useState<Record<string,string>>({});
  const history=useQuery({queryKey:['task-executions',task.id,appointment?.id??null],queryFn:()=>request<{executions:Execution[];dispatch_errors:Array<{seq:number;payload:{execution_id:string;error:string}}> }>(`/tasks/${task.id}/executions`),retry:false,
    refetchInterval:query=>query.state.data?.executions.some(item=>item.status==='running')?3000:false});
  const execution=history.data?.executions.find(item=>item.status==='running')??history.data?.executions.at(-1);
  const owned=execution&&appointment&&execution.appointment_id===appointment.id;
  function refresh() {void cache.invalidateQueries({queryKey:['task-executions',task.id]});onChange();}
  const claim=useMutation({mutationFn:()=>post(`/appointments/${appointment!.id}/claim`,{token:appointment!.token,task_id:task.id}),onSuccess:refresh});
  const run=useMutation({mutationFn:()=>post(`/executions/${execution!.id}/run`,{token:appointment!.token,timeout:600,access:'read-write'}),onSuccess:()=>{setConfirmed(false);refresh();}});
  const finish=useMutation({mutationFn:()=>task.status==='awaiting_acceptance'?post(`/tasks/${task.id}/complete`,{evidence}):post(`/executions/${execution!.id}/finish`,{token:appointment!.token,status:'done',evidence}),onSuccess:refresh});
  return <div className="org-execution"><Failure error={history.error}/>{history.data?.dispatch_errors.filter(event=>event.payload.execution_id===execution?.id).map(event=><p key={event.seq} className="error-box" role="alert">已保存的调度错误：{event.payload.error}。没有自动重放；请核对后显式处理。</p>)}<Failure error={claim.error}/><Failure error={run.error}/><Failure error={finish.error}/>
    {appointment&&['ready','interrupted'].includes(task.status)&&<button className="quiet-button" disabled={claim.isPending} onClick={()=>claim.mutate()}>以当前任职认领{task.status==='interrupted'?'并保留检查点':''}</button>}
    {!appointment&&['ready','interrupted'].includes(task.status)&&<small>等待此职责的有效任职者。</small>}
    {execution&&<><small>执行：{execution.id} / {stateLabels[execution.status]??execution.status}<br/>Runtime 清理：{execution.cleanup}{execution.run_id&&<> / Run {execution.run_id}</>}</small>
      {owned&&execution.status==='running'&&!execution.run_id&&<><label className="org-confirm"><input type="checkbox" checked={confirmed} onChange={event=>setConfirmed(event.target.checked)}/>确认调用此 Agent 的 Runtime，保留原生审批，可能消耗额度</label><button className="secondary-button" disabled={!confirmed||run.isPending} onClick={()=>run.mutate()}>启动当前执行</button></>}
      {owned&&execution.status==='running'&&<OrganizationRequests key={`${execution.id}/${appointment.token}`} executionId={execution.id} token={appointment.token} taskId={task.id} workspaceId={task.workspace_id} roleId={roleId} roles={roles}/>}
      {!!Object.keys(execution.checkpoint).length&&<details><summary>恢复检查点与实际运行结果</summary><pre>{JSON.stringify(execution.checkpoint,null,2)}</pre></details>}
      {((owned&&execution.status==='running'&&execution.cleanup==='confirmed')||task.status==='awaiting_acceptance')&&<form onSubmit={event=>{event.preventDefault();finish.mutate();}}><p className="hint">原生运行已结束；请实际核对成果后逐项验收。提交的是调用方声明。</p>{task.acceptance.map(criterion=><label key={criterion}>{criterion}<textarea required value={evidence[criterion]??''} onChange={event=>setEvidence(current=>({...current,[criterion]:event.target.value}))}/></label>)}<button className="secondary-button" disabled={finish.isPending}>保存证据并完成任务</button></form>}
    </>}
  </div>;
}
