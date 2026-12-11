import { lazy, Suspense, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { LayoutGrid, Folder, Network, ListTodo, Bot, Layers, Database, Timer, Puzzle, Settings, Plus, X, RefreshCw, Moon, Sun, ArrowUpRight, AlertTriangle } from 'lucide-react';
import type { ActivityEvent, ProjectMap, Region, Run, RuntimeInfo, Task, Workspace } from './data';
import { collection, formatTime, mergeEvents, reportedCost, semanticRegions, statusLabel, statusTone } from './data';
import { request, setAccessToken, subscribeEvents } from './api';
import { Activity } from './Activity';
const ProjectGraph = lazy(() => import('./ProjectGraph').then(module => ({default: module.ProjectGraph})));
const Extensions = lazy(() => import('./Extensions').then(module => ({default: module.Extensions})));
const Automation = lazy(() => import('./Automation').then(module => ({default: module.Automation})));
const Models = lazy(() => import('./Models').then(module => ({default: module.Models})));
const TerminalPanel = lazy(() => import('./TerminalPanel').then(module => ({default: module.TerminalPanel})));
const WorkspaceLifecycle = lazy(() => import('./WorkspaceTools').then(module => ({default: module.WorkspaceLifecycle})));
const MapMaintenance = lazy(() => import('./WorkspaceTools').then(module => ({default: module.MapMaintenance})));
const SemanticAnalysis = lazy(() => import('./SemanticAnalysis').then(module => ({default: module.SemanticAnalysis})));
const Memory = lazy(() => import('./Memory').then(module => ({default: module.Memory})));
const Organization = lazy(() => import('./Organization').then(module => ({default: module.Organization})));
const Changes = lazy(() => import('./Changes').then(module => ({default: module.Changes})));

const pages = [
  ['overview','概览',LayoutGrid], ['workspaces','工作空间',Folder], ['intelligence','项目认知',Network],
  ['tasks','任务',ListTodo], ['agents','Agent',Bot], ['models','模型',Layers],
  ['memory','记忆',Database], ['changes','代码变更',Folder], ['automation','自动化',Timer], ['extensions','扩展',Puzzle], ['settings','设置',Settings],
] as const;
type Page = typeof pages[number][0];

function Badge({value}: {value?: string}) { return <span className={`badge ${statusTone(value)}`}><i/>{statusLabel(value)}</span>; }
function Empty({title,children}: {title: string; children: React.ReactNode}) {
  return <div className="empty"><div className="empty-mark"><Layers size={24}/></div><h2>{title}</h2><p>{children}</p></div>;
}
function Failure({error}: {error: unknown}) {
  return error ? <div className="error-box" role="alert"><AlertTriangle size={16}/><span>{error instanceof Error ? error.message : String(error)}</span></div> : null;
}
function PanelDialog({title,button,children}: {title: string; button: React.ReactNode; children: React.ReactNode}) {
  return <Dialog.Root><Dialog.Trigger asChild>{button}</Dialog.Trigger><Dialog.Portal>
    <Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>{title}</Dialog.Title><Dialog.Description className="muted">只操作本机平台，不改原生 Agent 的配置或授权。</Dialog.Description>
      <Dialog.Close className="icon-button dialog-close" aria-label="关闭"><X size={18}/></Dialog.Close>{children}
    </Dialog.Content></Dialog.Portal></Dialog.Root>;
}

export default function App() {
  const cache = useQueryClient();
  const [page,setPage] = useState<Page>('overview');
  const [workspaceId,setWorkspaceId] = useState('');
  const [taskId,setTaskId] = useState('');
  const [region,setRegion] = useState<Region>();
  const [path,setPath] = useState('');
  const [workspaceKind,setWorkspaceKind] = useState('persistent');
  const [goal,setGoal] = useState('');
  const [acceptance,setAcceptance] = useState('');
  const [evidence,setEvidence] = useState<Record<string,string>>({});
  const [runtime,setRuntime] = useState('');
  const [terminalMode,setTerminalMode] = useState(false);
  const [terminalRun,setTerminalRun] = useState('');
  const [dark,setDark] = useState(true);
  const [events,setEvents] = useState<ActivityEvent[]>([]);
  const [stream,setStream] = useState(false);
  const [streamError,setStreamError] = useState('');
  const [accessToken,setToken] = useState('');
  const [connectionRevision,setConnectionRevision] = useState(0);

  const workspaces = useQuery({queryKey:['workspaces'],queryFn:async()=>collection<Workspace>(await request('/workspaces'),'workspaces'),retry:false});
  const active = workspaces.data?.find(ws=>ws.id===workspaceId) ?? workspaces.data?.[0];
  const id = active?.id;
  const tasks = useQuery({queryKey:['tasks',id],queryFn:async()=>collection<Task>(await request(`/tasks?workspace_id=${encodeURIComponent(id!)}`),'tasks'),enabled:!!id,retry:false});
  const runtimes = useQuery({queryKey:['runtimes'],queryFn:async()=>collection<RuntimeInfo>(await request('/runtimes'),'runtimes'),retry:false});
  const map = useQuery({queryKey:['map',id],queryFn:()=>request<ProjectMap>(`/workspaces/${id}/map`),enabled:!!id && ['overview','intelligence'].includes(page),retry:false});
  const runs = useQuery({queryKey:['runs',taskId],queryFn:async()=>collection<Run>(await request(`/tasks/${taskId}/runs`),'runs'),enabled:!!taskId,retry:false});

  const addWorkspace = useMutation({mutationFn:()=>request('/workspaces',{method:'POST',body:JSON.stringify({path,kind:workspaceKind})}),
    onSuccess:()=>{setPath('');void cache.invalidateQueries({queryKey:['workspaces']});}});
  const addTask = useMutation({mutationFn:()=>request<Task>('/tasks',{method:'POST',body:JSON.stringify({workspace_id:id,goal,acceptance:acceptance.split('\n').map(value=>value.trim()).filter(Boolean),constraints:[]})}),
    onSuccess:(task)=>{setGoal('');setAcceptance('');setTaskId(task.id);setPage('tasks');void cache.invalidateQueries({queryKey:['tasks',id]});}});
  const launch = useMutation({mutationFn:()=>request(`/tasks/${taskId}/runs`,{method:'POST',body:JSON.stringify({runtime,terminal:terminalMode&&runtimes.data?.find(item=>item.id===runtime)?.capabilities?.terminal_opt_in===true})}),
    onSuccess:()=>{void cache.invalidateQueries({queryKey:['runs',taskId]});void cache.invalidateQueries({queryKey:['tasks',id]});}});
  const complete = useMutation({mutationFn:()=>request(`/tasks/${taskId}/complete`,{method:'POST',body:JSON.stringify({evidence})}),
    onSuccess:()=>{setEvidence({});void cache.invalidateQueries({queryKey:['tasks',id]});}});
  const scan = useMutation({mutationFn:()=>request<ProjectMap>(`/workspaces/${id}/scan`,{method:'POST'}),
    onSuccess:(data)=>cache.setQueryData(['map',id],data)});
  const cancel = useMutation({mutationFn:(runId:string)=>request(`/runs/${runId}/cancel`,{method:'POST'}),onSuccess:()=>void cache.invalidateQueries({queryKey:['runs',taskId]})});

  useEffect(()=>{document.documentElement.dataset.theme=dark?'dark':'light';},[dark]);
  useEffect(()=>{setTaskId('');setRegion(undefined);},[id]);
  useEffect(()=>{setEvidence({});setTerminalRun('');},[taskId]);
  useEffect(()=>{setTerminalMode(false);},[runtime]);
  useEffect(()=>{setTerminalRun('');},[connectionRevision]);
  useEffect(()=>{
    const document=map.data;
    setRegion(current=>current&&document?(document.physical.regions.find(item=>item.id===current.id)??semanticRegions(document).find(item=>item.id===current.id)):undefined);
  },[map.data]);
  useEffect(()=>{
    setEvents([]);setStream(false);setStreamError('');
    if (!id) return;
    const controller = new AbortController();
    const parameters = new URLSearchParams({workspace_id:id});
    if (taskId) parameters.set('task_id',taskId);
    void request<unknown>(`/events?${parameters}`,{signal:controller.signal}).then(data=>{
      const history=collection<ActivityEvent>(data,'events');
      if (controller.signal.aborted) return;
      setEvents(mergeEvents([],history,id,taskId || undefined));
      const latest=history.length ? Math.max(...history.map(e=>e.seq)) : 0;
      parameters.set('after',String(latest));setStream(true);
      return subscribeEvents(parameters,controller.signal,event=>{
        setEvents(current=>mergeEvents(current,[event],id,taskId||undefined));
        if(event.kind.startsWith('project_map.')){
          void cache.invalidateQueries({queryKey:['map',id]});
          void cache.invalidateQueries({queryKey:['map-maintenance',id]});
        }
        if(event.kind.startsWith('memory.'))void cache.invalidateQueries({queryKey:['memories',id]});
        if (event.kind.startsWith('run.') || event.kind.startsWith('task.')) {
          void cache.invalidateQueries({queryKey:['tasks',id]});
          if (taskId) void cache.invalidateQueries({queryKey:['runs',taskId]});
        }
      });
    }).catch(error=>{if(!controller.signal.aborted)setStreamError(String(error.message??error));})
      .finally(()=>{if(!controller.signal.aborted)setStream(false);});
    return ()=>controller.abort();
  },[id,taskId,cache,connectionRevision]);

  const task = tasks.data?.find(t=>t.id===taskId);
  const cost = reportedCost(events);
  const title = pages.find(item=>item[0]===page)?.[1];
  const selectedRuntime = runtimes.data?.find(item=>item.id===runtime);
  function selectWorkspace(value:string) {setWorkspaceId(value);setTaskId('');setRegion(undefined);}
  function submit(event:FormEvent,action:()=>void){event.preventDefault();action();}

  return <div className="app-shell">
    <aside className="navigation"><a className="brand" href="#" onClick={event=>{event.preventDefault();setPage('overview');}}><span className="brand-symbol"><Layers size={22}/></span><span>PraxisMesh<small>人类主导的 Agent 组织</small></span></a>
      <nav aria-label="主导航">{pages.map(([key,label,Icon])=><button key={key} className={page===key?'active':''} onClick={()=>setPage(key)}><Icon size={17}/><span>{label}</span></button>)}</nav>
      <div className="nav-footer"><span><i className="indicator"/>无默认遥测</span><button className="icon-button" onClick={()=>setDark(!dark)} aria-label={dark?'切换浅色主题':'切换深色主题'}>{dark?<Sun size={17}/>:<Moon size={17}/>}</button></div>
    </aside>
    <div className="workspace-shell"><header className="topbar"><div className="breadcrumb"><span>工作台</span><span>/</span><strong>{title}</strong></div>
      <div className="top-actions"><span className="connection"><i className={`indicator ${workspaces.isSuccess?'good':''}`}/>{workspaces.isSuccess?'本机平台已连接':'平台未连接'}</span><button className="icon-button" aria-label="刷新数据" onClick={()=>void cache.invalidateQueries()}><RefreshCw size={16}/></button>
        <PanelDialog title="创建任务" button={<button className="primary-button" disabled={!active}><Plus size={15}/>新任务</button>}><form onSubmit={event=>submit(event,()=>addTask.mutate())}><label>任务目标<textarea value={goal} onChange={e=>setGoal(e.target.value)} required placeholder="描述你要完成的工作和可检查的结果"/></label><label>验收条件（每行一项）<textarea value={acceptance} onChange={e=>setAcceptance(e.target.value)} required placeholder="明确如何检查结果，不用退出码代替验收"/></label><p className="hint">只创建目标，不会立即调用模型。选择 Runtime 后才能开始执行。</p><Failure error={addTask.error}/><button className="primary-button" disabled={addTask.isPending}>创建任务</button></form></PanelDialog>
      </div></header>
      <div className="work-area"><main>
        <div className="page-heading"><div><h1>{title}</h1><p>{active ? active.root : '在任何目录开始工作，不需要向项目部署框架。'}</p></div>
          <select aria-label="选择工作空间" value={id??''} onChange={e=>selectWorkspace(e.target.value)}><option value="" disabled>选择工作空间</option>{workspaces.data?.map(ws=><option value={ws.id} key={ws.id}>{ws.root.split('/').pop()} / {statusLabel(ws.kind)}</option>)}</select></div>
        <Failure error={workspaces.error}/>
        {(page==='overview'||page==='workspaces') && <>
          <div className="workspace-toolbar"><h2>{page==='overview'?'继续工作':'已登记的工作空间'}</h2><PanelDialog title="接入工作空间" button={<button className="secondary-button"><Plus size={15}/>接入目录</button>}><form onSubmit={event=>submit(event,()=>addWorkspace.mutate())}><label>本机绝对路径<input value={path} onChange={e=>setPath(e.target.value)} required placeholder="/path/to/workspace"/></label><label>空间策略<select aria-label="空间策略" value={workspaceKind} onChange={event=>setWorkspaceKind(event.target.value)}><option value="persistent">持久项目</option><option value="temporary">临时工作</option><option value="external">外部空间（默认拒绝根外访问）</option></select></label><p className="hint">只登记目录，不复制、移动或删除源文件；持久状态保存在平台数据目录。</p><Failure error={addWorkspace.error}/><button className="primary-button" disabled={addWorkspace.isPending}>登记{statusLabel(workspaceKind)}工作空间</button></form></PanelDialog></div>
          <div className="workspace-list">{workspaces.data?.map(ws=><button className={`workspace-row ${ws.id===id?'selected':''}`} key={ws.id} onClick={()=>{selectWorkspace(ws.id);setPage('intelligence');}}><Folder size={20}/><span><strong>{ws.root.split('/').pop()}</strong><small>{ws.root}</small></span><span className="workspace-kind">{statusLabel(ws.kind)}</span><Badge value={ws.status}/><ArrowUpRight size={16}/></button>)}</div>
          {workspaces.isSuccess&&!workspaces.data.length&&<Empty title="从一个工作空间开始">接入现有目录即可创建任务。项目无需安装插件，也不会写入运行日志。</Empty>}
          {page==='workspaces'&&active&&<Suspense fallback={<p className="muted">正在读取生命周期…</p>}><WorkspaceLifecycle key={active.id} workspace={active}/></Suspense>}
          {page==='overview'&&active&&<><div className="section-title"><h2>当前任务</h2><button className="quiet-button" onClick={()=>setPage('tasks')}>查看任务</button></div><TaskList tasks={tasks.data??[]} selected={taskId} onSelect={value=>{setTaskId(value);setPage('tasks');}}/></>}
        </>}
        {page==='intelligence'&&<><div className="workspace-toolbar"><div><h2>持续项目认知</h2><p className="muted">结构扫描无需模型。语义分析与实际运行分别记录。</p></div><button className="secondary-button" disabled={!id||scan.isPending} onClick={()=>scan.mutate()}><RefreshCw size={15}/>{scan.isPending?'扫描中':'扫描 / 增量更新'}</button></div><Failure error={scan.error}/>{map.data?<Suspense fallback={<p className="muted">正在加载关系图…</p>}><ProjectGraph map={map.data} selected={region?.id} onSelect={setRegion}/></Suspense>:<Empty title="尚无可用的项目地图">选择工作空间后运行结构扫描。地图缺失或过时不会阻止任务。</Empty>}<Failure error={map.error}/>{id&&<Suspense fallback={<p className="muted">正在读取周期维护…</p>}><SemanticAnalysis key={`semantic/${id}`} workspaceId={id} runtimes={runtimes.data??[]} onTasks={()=>{void cache.invalidateQueries({queryKey:['tasks',id]});setTaskId('');setPage('tasks');}}/><MapMaintenance key={id} workspaceId={id} onAutomation={()=>setPage('automation')}/></Suspense>}</>}
        {page==='tasks'&&<><TaskList tasks={tasks.data??[]} selected={taskId} onSelect={setTaskId}/><Failure error={tasks.error}/>{task&&<section className="run-panel"><div className="section-title"><h2>实际执行</h2><Badge value={task.status}/></div><p>{task.goal}</p><div className="run-controls"><select aria-label="选择 Runtime" value={runtime} onChange={e=>setRuntime(e.target.value)}><option value="">选择已安装的 Runtime</option>{runtimes.data?.map(rt=><option key={rt.id} value={rt.id} disabled={!rt.available}>{rt.id}{!rt.available?'（不可用）':''}</option>)}</select><label className="terminal-opt-in"><input type="checkbox" checked={terminalMode} disabled={selectedRuntime?.capabilities?.terminal_opt_in!==true} onChange={event=>setTerminalMode(event.target.checked)}/>显式启用原生 PTY 交互</label><button className="primary-button" disabled={!selectedRuntime?.available||launch.isPending} onClick={()=>launch.mutate()}>开始执行</button></div><p className="hint">执行保留原生 Runtime 的权限与费用规则；退出码不单独证明任务成功。</p><Failure error={launch.error}/><Failure error={cancel.error}/><Failure error={complete.error}/>{(task.status==='awaiting_acceptance'||(task.status==='running'&&runs.data?.at(-1)?.status==='succeeded'))&&<form onSubmit={event=>submit(event,()=>complete.mutate())}><h3>提交目标验收证据</h3><p className="hint">这是调用方验收声明，不代表平台独立验证了产物。请逐项填写实际证据，未验证时保持等待。</p>{task.acceptance?.map(criterion=><label key={criterion}>{criterion}<textarea required value={evidence[criterion]??''} onChange={event=>setEvidence(current=>({...current,[criterion]:event.target.value}))}/></label>)}<button className="primary-button" disabled={complete.isPending||!task.acceptance?.length}>提交验收声明</button></form>}{runs.data?.map(run=><div className="run-row" key={run.id}><span><strong>{run.runtime}</strong><small>{run.id}</small></span><Badge value={run.status}/><span>退出码 {run.process_exit_code??'未知'}</span>{run.result?.terminal===true&&<button className="quiet-button" onClick={()=>setTerminalRun(run.id)}>打开原生终端 / 回放</button>}{['running','pending'].includes(run.status)&&<button className="quiet-button" onClick={()=>cancel.mutate(run.id)}>取消</button>}</div>)}{terminalRun&&<Suspense fallback={<p className="muted">正在加载原生终端…</p>}><TerminalPanel key={`${taskId}/${terminalRun}/${connectionRevision}`} taskId={taskId} runId={terminalRun} onClose={()=>setTerminalRun('')}/></Suspense>}</section>}</>}
        {page==='agents'&&<><Suspense fallback={<p className="muted">正在读取组织职责与任职…</p>}><Organization key={id??'all'} workspaceId={id}/></Suspense><h2 className="section-title">可发现的 Runtime</h2><p className="muted">可执行程序存在不等于已认证、已授权或模型可用。</p><Failure error={runtimes.error}/><div className="runtime-list">{runtimes.data?.map(rt=><section className="runtime-row" key={rt.id}><Bot size={22}/><div><h3>{rt.id}</h3><p>{rt.executable??rt.reason??'未报告可执行路径'}</p><div className="capability-tags">{Object.entries(rt.capabilities??{}).map(([key,value])=><span key={key}>{key}: {String(value)}</span>)}</div></div><Badge value={rt.available?'available':'unavailable'}/></section>)}</div></>}
        {page==='memory'&&(id?<Suspense fallback={<p className="muted">正在读取工作空间记忆…</p>}><Memory key={id} workspaceId={id}/></Suspense>:<Empty title="先选择工作空间">接入目录后，可以检索和管理有来源的工作空间记忆。</Empty>)}
        {page==='changes'&&(id?<Suspense fallback={<p className="muted">正在读取代码变更…</p>}><Changes key={id} workspaceId={id}/></Suspense>:<Empty title="先选择工作空间">代码变更只读取已登记工作空间，不接受任意仓库路径。</Empty>)}
        {page==='extensions'&&<Suspense fallback={<p className="muted">正在读取插件服务…</p>}><Extensions/></Suspense>}
        {page==='automation'&&<Suspense fallback={<p className="muted">正在读取调度服务…</p>}><Automation key={id} workspaceId={id} runtimes={runtimes.data??[]}/></Suspense>}
        {page==='models'&&<Suspense fallback={<p className="muted">正在加载能力需求…</p>}><Models/></Suspense>}
        {page==='settings'&&<section className="settings-panel"><h2>连接与隐私</h2><dl><dt>API</dt><dd>当前服务的 /api，同源访问</dd><dt>数据</dt><dd>平台集中存储，不向项目写入会话和缓存</dd><dt>遥测</dt><dd>工作台不加载远程字体、CDN 或统计脚本</dd><dt>接管</dt><dd>不会自动修改原生 Agent settings 或权限</dd></dl><form onSubmit={event=>submit(event,()=>{setAccessToken(accessToken);setConnectionRevision(value=>value+1);void cache.invalidateQueries();})}><label>本机平台访问令牌（如服务端要求）<input type="password" autoComplete="off" value={accessToken} onChange={e=>setToken(e.target.value)} /></label><p className="hint">仅保存在当前页面内存中；不会写入 URL、浏览器持久存储或发送给外部服务。</p><button className="primary-button">应用当前页面连接</button></form></section>}
      </main><aside className="inspector"><div className="inspector-title">检查器 <span>当前选择</span></div>
        {region&&map.data?<><div className="inspector-icon"><Network size={24}/></div><h2>{region.path}</h2><p>{region.responsibility??'区域职责尚未经过语义分析。'}</p><dl><dt>职责认知</dt><dd>{region.understanding}</dd><dt>风险评估</dt><dd>{region.risk_assessment==='unknown'?'未知，不表示低风险':region.risk_assessment}</dd><dt>运行验证</dt><dd>{map.data.semantic.runtime_verified?'已报告验证':'未验证'}</dd></dl><h3>相关文件</h3><ul className="file-list">{region.file_ids.map(fileId=>{const file=map.data!.physical.files.find(item=>item.id===fileId);return <li key={fileId}>{file?.path??fileId}<small>{file?.analysis.status??'未知'}</small></li>;})}</ul><h3>静态入口</h3>{region.entries.length?region.entries.map((entry,index)=><code key={index}>{entry.command??entry.path??entry.source}</code>):<p>未提取到入口，不代表不存在。</p>}</>
        :task?<><div className="inspector-icon"><ListTodo size={24}/></div><Badge value={task.status}/><h2>{task.goal}</h2><dl><dt>Task</dt><dd>{task.id}</dd><dt>任务片</dt><dd>{task.slice_id}</dd><dt>创建时间</dt><dd>{formatTime(task.created_at)}</dd><dt>费用</dt><dd>{cost===null?'未报告':`$${cost.toFixed(4)}（已报告部分）`}</dd></dl><p className="hint">此处仅显示已选任务的数据，不广播其他任务片的临时上下文。</p></>
        :<><div className="inspector-icon"><Layers size={24}/></div><h2>让工作可见</h2><p>选择一个任务或项目区域，查看它的文件、运行事件与上下文。</p><div className="inspector-note"><span>数据的边界</span><p>未知保持未知。静态结构不等于语义理解，进程结束不等于目标完成。</p></div></>}
      </aside></div><Activity events={events} connected={stream} error={streamError}/>
    </div>
  </div>;
}

function TaskList({tasks,selected,onSelect}:{tasks:Task[];selected:string;onSelect:(id:string)=>void}) {
  return tasks.length?<div className="task-list">{tasks.map(task=><button className={`task-row ${selected===task.id?'selected':''}`} key={task.id} onClick={()=>onSelect(task.id)}><span className="task-glyph"><ListTodo size={17}/></span><span><strong>{task.goal}</strong><small>{task.id}</small></span><Badge value={task.status}/><span className="task-date">{formatTime(task.created_at)}</span></button>)}</div>
    :<Empty title="尚无任务">创建一个明确目标；简单工作可以只用一个 Agent。</Empty>;
}
