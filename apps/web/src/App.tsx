import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { Menu, Folder, Network, ListTodo, Bot, Layers, Plus, X, RefreshCw, Moon, Sun, ArrowUpRight, AlertTriangle } from 'lucide-react';
import { scrollToTask, TaskContext, TaskRuns, Banner, Deployment, Finder, Mark, ModelPanel, Overview, pages, RecentRuns, type Page } from './Desk';
import { Resources } from './Resources';
import type { ActivityEvent, ProjectMap, Region, Run, RuntimeInfo, Task, Workspace } from './data';
import { collection, formatTime, mergeEvents, reportedCost, runtimeLabel, semanticRegions, statusLabel, statusTone } from './data';
import { clearBrowserSession, getAuthenticationError, request, setAccessToken, subscribeEvents } from './api';
import { Activity } from './Activity';
import { useTaskCommands } from './useTaskCommands';
import type { ProjectView } from './ProjectGraph';
import { initialTaskView, TaskList } from './TaskList';
import { TaskDefinition } from './TaskDefinition';
import { RunOptions, useRunOptions } from './RunOptions';
import './ProjectExperience.css';
const ProjectGraph = lazy(() => import('./ProjectGraph').then(module => ({default: module.ProjectGraph})));
const Extensions = lazy(() => import('./Extensions').then(module => ({default: module.Extensions})));
const Automation = lazy(() => import('./Automation').then(module => ({default: module.Automation})));
const Models = lazy(() => import('./Models').then(module => ({default: module.Models})));
const Gateway = lazy(() => import('./Gateway').then(module => ({default: module.Gateway})));
const TerminalPanel = lazy(() => import('./TerminalPanel').then(module => ({default: module.TerminalPanel})));
const RunLogs = lazy(() => import('./RunLogs').then(module => ({default: module.RunLogs})));
const WorkspaceLifecycle = lazy(() => import('./WorkspaceTools').then(module => ({default: module.WorkspaceLifecycle})));
const MapMaintenance = lazy(() => import('./WorkspaceTools').then(module => ({default: module.MapMaintenance})));
const SemanticAnalysis = lazy(() => import('./SemanticAnalysis').then(module => ({default: module.SemanticAnalysis})));
const Memory = lazy(() => import('./Memory').then(module => ({default: module.Memory})));
const Organization = lazy(() => import('./Organization').then(module => ({default: module.Organization})));
const Changes = lazy(() => import('./Changes').then(module => ({default: module.Changes})));

type Navigation = {page:Page; workspaceId:string; taskId:string; runId:string; view:'pools'|'targets'|'service'};
type TaskDraft = {
  goal:string; context:string; constraints:string; acceptance:string; sourceTaskId?:string;
  constraintItems?:string[]; acceptanceItems?:string[];
};
const emptyTaskDraft:TaskDraft={goal:'',context:'',constraints:'',acceptance:''};
function taskLines(value:string) {return value.split('\n').map(item=>item.trim()).filter(Boolean);}

function readNavigation(): Navigation {
  const parameters=new URLSearchParams(window.location.search);
  const requested=parameters.get('page')==='models'?'gateway':parameters.get('page');
  const page=pages.find(([key])=>key===requested)?.[0]??'overview';
  const view=parameters.get('view');
  return {
    page,
    view:page==='gateway'&&(view==='targets'||view==='service')?view:'pools',
    runId:parameters.get('run')??'',
    workspaceId:parameters.get('workspace')??'',
    taskId:parameters.get('task')??'',
  };
}

function useNavigation() {
  const [location,setLocation]=useState(readNavigation);
  useEffect(()=>{
    const restore=()=>setLocation(readNavigation());
    window.addEventListener('popstate',restore);
    return ()=>window.removeEventListener('popstate',restore);
  },[]);
  const navigate=useCallback((patch:Partial<Navigation>,replace=false)=>{
    const current=readNavigation();
    const next={...current,...patch};
    if(next.page!=='gateway')next.view='pools';
    if(!next.taskId||((next.taskId!==current.taskId||next.workspaceId!==current.workspaceId)&&patch.runId===undefined))next.runId='';
    if(next.page===current.page&&next.workspaceId===current.workspaceId&&next.taskId===current.taskId
      &&next.view===current.view&&next.runId===current.runId)return;
    const url=new URL(window.location.href);
    for(const [key,value] of [['page',next.page],['workspace',next.workspaceId],['task',next.taskId],['run',next.runId],['view',next.view==='pools'?'':next.view]]) {
      if(value)url.searchParams.set(key,value);else url.searchParams.delete(key);
    }
    window.history[replace?'replaceState':'pushState'](window.history.state,'',url);
    setLocation(next);
  },[]);
  return [location,navigate] as const;
}

function Badge({value}: {value?: string}) { return <span className={`badge ${statusTone(value)}`}><i/>{statusLabel(value)}</span>; }
function Empty({title,children}: {title: string; children: React.ReactNode}) {
  return <div className="empty"><div className="empty-mark"><Layers size={24}/></div><h2>{title}</h2><p>{children}</p></div>;
}
function Failure({error}: {error: unknown}) {
  return error ? <div className="error-box" role="alert"><AlertTriangle size={16}/><span>{error instanceof Error ? error.message : String(error)}</span></div> : null;
}
function PanelDialog({title,button,children,open,onOpenChange,pending}: {
  title: string; button: React.ReactNode; children: React.ReactNode;
  open: boolean; onOpenChange: (open:boolean)=>void; pending: boolean;
}) {
  return <Dialog.Root open={open} onOpenChange={value=>{if(!pending)onOpenChange(value);}}><Dialog.Trigger asChild>{button}</Dialog.Trigger><Dialog.Portal>
    <Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content" aria-busy={pending}>
      <Dialog.Title>{title}</Dialog.Title><Dialog.Description className="muted">只操作本机平台，不改原生 Agent 的配置或授权。</Dialog.Description>
      <Dialog.Close className="icon-button dialog-close" aria-label="关闭" disabled={pending}><X size={18}/></Dialog.Close>{children}
    </Dialog.Content></Dialog.Portal></Dialog.Root>;
}

export default function App() {
  const cache = useQueryClient();
  const [location,navigate] = useNavigation();
  const {page,workspaceId} = location;
  const [taskView,setTaskView]=useState(initialTaskView);
  const [projectView,setProjectView]=useState<ProjectView>({view:'list',semantic:false});
  const [region,setRegion] = useState<Region>();
  const [fileLimit,setFileLimit]=useState(50);
  useEffect(()=>setFileLimit(50),[region?.id]);
  const [path,setPath] = useState('');
  const [workspaceDialog,setWorkspaceDialog] = useState(false);
  const [taskDialog,setTaskDialog] = useState(false);
  const [workspaceKind,setWorkspaceKind] = useState('persistent');
  const [taskDrafts,setTaskDrafts] = useState<Record<string,TaskDraft>>({});
  const [draftWorkspace,setDraftWorkspace] = useState<Workspace>();
  const draft=taskDrafts[draftWorkspace?.id??'']??emptyTaskDraft;
  const taskInput={workspace_id:draftWorkspace?.id??'',goal:draft.goal.trim(),context:draft.context,
    constraints:draft.constraintItems??taskLines(draft.constraints),acceptance:draft.acceptanceItems??taskLines(draft.acceptance)};
  const draftError=draft.goal.length>64000||draft.context.length>64000?'目标与背景资料分别最多 64000 个字符。'
    :taskInput.constraints.length>100||taskInput.acceptance.length>100?'约束与验收条件分别最多 100 项。':'';
  function updateDraft(patch:Partial<TaskDraft>) {
    if(draftWorkspace)setTaskDrafts(current=>({...current,[draftWorkspace.id]:{...(current[draftWorkspace.id]??emptyTaskDraft),...patch}}));
  }
  const [evidenceDrafts,setEvidenceDrafts]=useState<Record<string,Record<string,string>>>({});
  const [runtime,setRuntime] = useState('');
  const [terminalMode,setTerminalMode] = useState(false);
  const [terminalRun,setTerminalRun] = useState('');
  const [menu,setMenu]=useState(false);
  const [filter,setFilter]=useState('');
  const [spaceLimit,setSpaceLimit]=useState(30);
  const [dark,setDark] = useState(()=>{
    try {return window.localStorage.getItem('praxismesh-workbench-theme')!=='light';}
    catch {return true;}
  });
  const [events,setEvents] = useState<ActivityEvent[]>([]);
  const [stream,setStream] = useState(false);
  const [streamError,setStreamError] = useState('');
  const [accessToken,setToken] = useState('');
  const [connectionRevision,setConnectionRevision] = useState(0);
  const authenticationError = getAuthenticationError();

  const workspaces = useQuery({queryKey:['workspaces'],queryFn:async()=>collection<Workspace>(await request('/workspaces'),'workspaces'),retry:false});
  const active = workspaceId ? workspaces.data?.find(ws=>ws.id===workspaceId) : workspaces.data?.[0];
  const id = active?.id;
  const spaces=page==='workspaces'?workspaces.data?.filter(ws=>ws.root.toLowerCase().includes(filter.trim().toLowerCase())):undefined;
  const features=useQuery({queryKey:['capabilities'],queryFn:()=>request<{capabilities:Record<string,{enabled:boolean}>}>('/capabilities'),
    enabled:workspaces.isSuccess&&(page==='settings'||page==='extensions')});
  const tasks = useQuery({queryKey:['tasks',id],queryFn:async()=>collection<Task>(await request(`/tasks?workspace_id=${encodeURIComponent(id!)}`),'tasks'),enabled:!!id,retry:false});
  const task = tasks.data?.find(item=>item.id===location.taskId&&item.workspace_id===id);
  const taskId = task?.id??'';
  const evidence=evidenceDrafts[taskId]??{};
  const runtimes = useQuery({queryKey:['runtimes'],queryFn:async()=>collection<RuntimeInfo>(await request('/runtimes'),'runtimes'),retry:false});
  const selectedRuntime = runtimes.data?.find(item=>item.id===runtime);
  const runOptions=useRunOptions(runtime,taskId,connectionRevision,selectedRuntime?.capabilities?.native_tasks===true);
  const map = useQuery({queryKey:['map',id],queryFn:()=>request<ProjectMap>(`/workspaces/${id}/map`),enabled:!!id && page==='intelligence',retry:false});
  const runs = useQuery({queryKey:['runs',taskId],queryFn:async()=>collection<Run>(await request(`/tasks/${taskId}/runs`),'runs'),enabled:!!taskId,retry:false});

  const addWorkspace = useMutation({mutationFn:(input:{path:string;kind:string})=>request<Workspace>('/workspaces',{method:'POST',body:JSON.stringify(input)}),
    onSuccess:(workspace)=>{
      cache.setQueryData<Workspace[]>(['workspaces'],current=>[workspace,...(current??[]).filter(item=>item.id!==workspace.id)]);
      navigate({page:'intelligence',workspaceId:workspace.id,taskId:''});setPath('');setWorkspaceDialog(false);
      void cache.invalidateQueries({queryKey:['workspaces']});
      scan.mutate(workspace.id);
    }});
  const {addTask,launch,complete,cancel,recover} = useTaskCommands(taskId,task=>{
    setTaskDrafts(current=>({...current,[task.workspace_id]:emptyTaskDraft}));setTaskDialog(false);
    navigate({page:'tasks',workspaceId:task.workspace_id,taskId:task.id});
  },completedId=>setEvidenceDrafts(current=>{
    const next={...current};
    delete next[completedId];
    return next;
  }));
  const scan = useMutation({mutationKey:['map-scan',id],
    mutationFn:(workspaceId:string)=>request<ProjectMap>(`/workspaces/${workspaceId}/scan`,{method:'POST'}),
    onSuccess:(data,workspaceId)=>cache.setQueryData(['map',workspaceId],data)});
  const scanStates = useMutationState({filters:{mutationKey:['map-scan',id],exact:true}});
  const scanPending = scanStates.some(state=>state.status==='pending');
  const logout = useMutation({
    mutationFn:()=>request<{authenticated:boolean}>('/auth/logout',{method:'POST'}),
    onSettled:()=>{
      clearBrowserSession();
      setAccessToken('');
      setToken('');
      navigate({page:'overview',workspaceId:'',taskId:''},true);setEvents([]);
      setTaskDrafts({});setEvidenceDrafts({});setTaskView(initialTaskView);setDraftWorkspace(undefined);setTaskDialog(false);
      cache.clear();
      setConnectionRevision(value=>value+1);
    },
  });

  useEffect(()=>{
    const theme=dark?'dark':'light';
    document.documentElement.dataset.theme=theme;
    try {window.localStorage.setItem('praxismesh-workbench-theme',theme);} catch { /* 存储不可用时仍可在当前页面切换。 */ }
  },[dark]);
  useEffect(()=>{
    if(workspaces.isSuccess&&!workspaceId&&workspaces.data[0])navigate({workspaceId:workspaces.data[0].id},true);
  },[workspaces.isSuccess,workspaces.data,workspaceId,navigate]);
  useEffect(()=>{setEvidenceDrafts({});setTaskView(initialTaskView);setRegion(undefined);setProjectView({view:'list',semantic:false});},[id]);
  // 链接只是定位请求；工作空间、任务和运行的归属依次由 API 列表确认。
  const logRun=location.runId&&runs.isSuccess&&runs.data.some(run=>run.id===location.runId)?location.runId:'';
  useEffect(()=>{setTerminalRun('');setTerminalMode(false);},[taskId]);
  useEffect(()=>{
    document.querySelector('main')?.scrollTo(0,0);
    const nav=document.getElementById('desk-nav');
    const selected=nav?.querySelector<HTMLElement>('[aria-current=page]');
    if(nav&&selected&&nav.scrollWidth>nav.clientWidth)nav.scrollLeft=selected.offsetLeft-12;
    window.scrollTo(0,0);
    if(page==='tasks'&&taskId)scrollToTask(!!logRun);
  },[page,taskId,logRun,id]);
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
          void cache.invalidateQueries({queryKey:['recent-runs',id]});
          void cache.invalidateQueries({queryKey:['tasks',id]});
          if (taskId) void cache.invalidateQueries({queryKey:['runs',taskId]});
        }
      });
    }).catch(error=>{if(!controller.signal.aborted)setStreamError(String(error.message??error));})
      .finally(()=>{if(!controller.signal.aborted)setStream(false);});
    return ()=>controller.abort();
  },[id,taskId,cache,connectionRevision]);

  const cost = reportedCost(events);
  const title = pages.find(item=>item[0]===page)?.[1];
  useEffect(()=>{document.title=`${title} · PraxisMesh`;},[title]);
  const executionBlocker = !runs.isSuccess ? '先读取执行记录，再开始执行。'
    : runs.data.some(run=>['pending','running'].includes(run.status)) ? '此任务已有活跃运行；请查看执行记录，避免重复执行。'
    : task&&['succeeded','done','failed','cancelled'].includes(task.status) ? '此任务已终结；失败或取消只能从带 Session 的执行记录显式恢复，已验收成功请创建新任务。' : runOptions.blocker;
  const activeRun = runs.data?.some(run=>['pending','running'].includes(run.status)) ?? true;
  function resumeBlocker(run:Run) {
    const info = runtimes.data?.find(item=>item.id===run.runtime);
    if (!run.session_id) return '';
    if (!runs.isSuccess || activeRun || launch.pending || !task || ['succeeded','done'].includes(task.status)) return '';
    if (!info?.available) return `${runtimeLabel(run.runtime)} 当前不可用，不能恢复此 Session。`;
    if (info.capabilities?.resume !== true) return `${runtimeLabel(run.runtime)} 未声明 Session 恢复能力。`;
    return null;
  }
  function resumeRun(run:Run) {
    if (resumeBlocker(run)!==null || !id) return;
    if (!window.confirm(`将用 ${runtimeLabel(run.runtime)} 恢复原生 Session ${run.session_id} 并新建一次 Run。\n这会调用原生 Runtime，可能消耗额度；不会自动重试或判定任务完成。继续？`)) return;
    launch.mutate({taskId,workspaceId:id,runtime:run.runtime,terminal:false,session_id:run.session_id,resume_from_run_id:run.id});
  }
  function recoverRun(run:Run) {
    if (!id || recover.pending) return;
    if (!window.confirm('仅在已确认原宿主进程已停止时继续。\n平台只把此 Run 标为“未知”并释放任务占用，不会结束原生进程、清理副作用或重新执行。\n如果原进程仍在其他终端运行，请先在原处停止。继续？')) return;
    recover.mutate({taskId,workspaceId:id,runId:run.id});
  }
  function reuseTaskDefinition(source:Task) {
    if(!active||source.workspace_id!==active.id||addTask.isPending)return;
    const previous=taskDrafts[active.id];
    if(previous&&(previous.goal||previous.context||previous.constraints||previous.acceptance)
        &&!window.confirm('此工作空间已有未提交草稿。用当前任务定义替换它？'))return;
    setDraftWorkspace(active);
    setTaskDrafts(current=>({...current,[active.id]:{goal:source.goal,context:source.context??'',
      constraints:(source.constraints??[]).join('\n'),acceptance:(source.acceptance??[]).join('\n'),
      constraintItems:source.constraints??[],acceptanceItems:source.acceptance??[],sourceTaskId:source.id}}));
    addTask.reset();setTaskDialog(true);
  }
  function setPage(value:Page) {setMenu(false);navigate({page:value});}
  function setTaskId(value:string,run?:string) {
    if(page==='tasks'&&value===taskId&&(run??'')===location.runId)scrollToTask(!!logRun);
    navigate({page:'tasks',workspaceId:id??'',taskId:value,runId:run??''});
  }
  function selectWorkspace(value:string) {navigate({workspaceId:value,taskId:''});setRegion(undefined);}
  function submit(event:FormEvent,action:()=>void){event.preventDefault();action();}

  const connectDirectory=<PanelDialog title="接入工作空间" open={workspaceDialog} onOpenChange={open=>{setWorkspaceDialog(open);if(open)addWorkspace.reset();}} pending={addWorkspace.isPending} button={<button className="secondary-button"><Plus size={15}/>接入目录</button>}>
            <form onSubmit={event=>submit(event,()=>{if(!addWorkspace.isPending&&path.trim())addWorkspace.mutate({path:path.trim(),kind:workspaceKind});})}>
              <fieldset className="dialog-fields" disabled={addWorkspace.isPending}>
                <label>本机绝对路径<input value={path} onChange={e=>setPath(e.target.value)} required placeholder="/path/to/workspace"/></label>
                <label>空间策略<select aria-label="空间策略" value={workspaceKind} onChange={event=>setWorkspaceKind(event.target.value)}><option value="persistent">持久项目</option><option value="temporary">临时工作</option><option value="external">外部空间（默认拒绝根外访问）</option></select></label>
                <p className="hint">接入后自动识别项目结构。不复制、移动或删除源文件，不调用模型。</p>
                <Failure error={addWorkspace.error}/><button className="primary-button" disabled={!path.trim()}>{addWorkspace.isPending?'登记中…':`登记${statusLabel(workspaceKind)}工作空间`}</button>
              </fieldset>
            </form>
          </PanelDialog>;
  const picker=workspaces.data && workspaces.data.length>60
    ? <Finder directoryOnly current={active} workspaces={workspaces.data} select={selectWorkspace}/>
    : <select aria-label="选择工作空间" value={id??''} onChange={e=>selectWorkspace(e.target.value)}>
    <option value="" disabled>选择工作空间</option>{workspaces.data?.map(ws=><option value={ws.id} key={ws.id}>{ws.root.split('/').pop()} / {statusLabel(ws.kind)}</option>)}
  </select>;
  return <div className="app-shell">
    <aside className="navigation"><a className="brand" href="#" onClick={event=>{event.preventDefault();setPage('overview');}}><span className="brand-symbol"><Mark/></span><span>PraxisMesh</span></a>
      <button className="icon-button menu-toggle" aria-label={menu?'收起导航':'展开导航'} aria-expanded={menu} aria-controls="desk-nav" onClick={()=>setMenu(!menu)}>{menu?<X/>:<Menu/>}</button>
      <nav id="desk-nav" className={menu?'expanded':''} aria-label="主导航">{pages.map(([key,label,Icon])=><button key={key} aria-label={label} title={label} data-page={key} className={page===key?'active':''} aria-current={page===key?'page':undefined} onClick={()=>setPage(key)}><Icon size={24} strokeWidth={1.8}/><span>{label}</span></button>)}</nav>
      <div className="nav-footer"><span><i className="indicator"/>无默认遥测</span><button className="icon-button" onClick={()=>setDark(!dark)} aria-label={dark?'切换浅色主题':'切换深色主题'}>{dark?<Sun size={17}/>:<Moon size={17}/>}</button></div>
    </aside>
    <div className="workspace-shell"><header className="topbar"><Finder workspaces={workspaces.data??[]} tasks={tasks.data??[]} go={setPage} pick={setTaskId} dark={dark} toggle={()=>setDark(!dark)}
        select={value=>navigate({page:'overview',workspaceId:value,taskId:''})}/>
      {picker}
      <div className="top-actions"><span className="connection"><i className={`indicator ${workspaces.isSuccess?'good':''}`}/>{workspaces.isSuccess?'本机平台已连接':'平台未连接'}</span><button className="icon-button" aria-label="刷新数据" onClick={()=>void cache.invalidateQueries()}><RefreshCw size={16}/></button>
        <PanelDialog title="创建任务" open={taskDialog} onOpenChange={open=>{setTaskDialog(open);if(open){setDraftWorkspace(active);addTask.reset();}}} pending={addTask.isPending} button={<button className="primary-button" disabled={!active||!workspaces.isSuccess}><Plus size={15}/>新任务</button>}>
          <form onSubmit={event=>submit(event,()=>{if(!addTask.isPending&&taskInput.workspace_id&&taskInput.goal&&taskInput.acceptance.length&&!draftError)addTask.mutate(taskInput);})}>
            <fieldset className="dialog-fields" disabled={addTask.isPending}>
              <p className="hint">任务归属：{draftWorkspace?.root}</p>
              {draft.sourceTaskId&&<p className="hint">定义来自 {draft.sourceTaskId}；仅复用文本，不复制角色、依赖、Session、收据、记忆或验收声明。新任务仍需显式执行。</p>}
              <label htmlFor="task-draft-goal">任务目标</label><textarea id="task-draft-goal" value={draft.goal} onChange={e=>updateDraft({goal:e.target.value})} required maxLength={64000} placeholder="描述你要完成的工作和可检查的结果"/>
              <label htmlFor="task-draft-context">背景资料（可选）</label><textarea id="task-draft-context" value={draft.context} onChange={e=>updateDraft({context:e.target.value})} maxLength={64000} placeholder="问题现象、相关文件、已有结论；不要填写凭据"/>
              <label htmlFor="task-draft-constraints">执行约束（每行一项，可选）</label><textarea id="task-draft-constraints" value={draft.constraints} onChange={e=>updateDraft({constraints:e.target.value,constraintItems:undefined})} placeholder="例如：保留未提交修改；不改生产配置"/>
              <label htmlFor="task-draft-acceptance">验收条件（每行一项）</label><textarea id="task-draft-acceptance" value={draft.acceptance} onChange={e=>updateDraft({acceptance:e.target.value,acceptanceItems:undefined})} required placeholder="明确如何检查结果，不用退出码代替验收"/>
              <p className="hint">背景和约束随任务交给所选 Runtime，不扩大原生权限。只创建目标，不会立即调用模型。未提交草稿按工作空间保留在当前页面内存中，刷新后不保留。</p>
              {draft.acceptanceItems?.some(item=>item.includes('\n'))||draft.constraintItems?.some(item=>item.includes('\n'))?<p className="hint">原定义包含多行条目，未编辑的列表保持原样；编辑列表后按每行一项解析。</p>:null}
              <Failure error={draftError||addTask.error}/><button className="primary-button" disabled={!taskInput.workspace_id||!taskInput.goal||!taskInput.acceptance.length||!!draftError}>{addTask.isPending?'创建中…':'创建任务'}</button>
            </fieldset>
          </form>
        </PanelDialog>
      </div></header>
      {task&&<TaskContext task={task} page={page} go={setPage} clear={()=>navigate({taskId:''})}
        targets={()=>navigate({page:'gateway',view:'targets'})} logOpen={!!logRun}/>}
      <div className={`work-area ${!['intelligence','tasks'].includes(page)?'gateway-work-area':''}`}><main>
        {page!=='overview'&&<div className="page-heading"><div><h1>{title}</h1><p>{page==='gateway'?'查看运行状态，选择执行目标或管理服务连接。':page==='resources'?'查看新作业还能申请多少算力。':active?.root}</p></div></div>}
        <Failure error={authenticationError}/>
        {!workspaceDialog&&<Failure error={addWorkspace.error}/>}
        {workspaces.isSuccess&&workspaceId&&!active&&<>
          <Failure error="此工作空间不可用，可能已移除或链接已失效。"/>
          <button className="secondary-button" onClick={()=>navigate({page:workspaces.data[0]?page:'workspaces',workspaceId:workspaces.data[0]?.id??'',taskId:''})}>返回可用工作空间</button>
        </>}
        {id&&tasks.isSuccess&&location.taskId&&!task&&<Failure error="此任务不在当前工作空间中，可能已移除或链接不匹配。"/>}
        {workspaces.isPending&&<p className="muted" role="status">正在连接本机平台…</p>}
        <Failure error={authenticationError ? undefined : workspaces.error}/>
        {workspaces.isError&&<button className="secondary-button" disabled={workspaces.isFetching} onClick={()=>void workspaces.refetch()}>重试连接平台</button>}
        {workspaces.isError&&page!=='settings'&&<button className="quiet-button" onClick={()=>setPage('settings')}>连接设置</button>}
        {(page==='overview'||page==='workspaces') && <>
          {page==='overview'?<Banner workspace={active} go={setPage}>{connectDirectory}</Banner>:
            <div className="workspace-toolbar"><h2>已登记的工作空间</h2>{connectDirectory}</div>}
          {page==='workspaces'&&<>
          <input className="space-search" aria-label="搜索工作空间" type="search" placeholder={`按路径搜索 ${workspaces.data?.length??0} 个目录`} value={filter} onChange={e=>{setFilter(e.target.value);setSpaceLimit(30);}}/>
          {filter&&spaces?.length===0&&<p>没有匹配的目录。</p>}
          <div className="workspace-list">{spaces?.slice(0,spaceLimit).map(ws=><button className={`workspace-row ${ws.id===id?'selected':''}`} key={ws.id} onClick={()=>navigate({page:'intelligence',workspaceId:ws.id,taskId:''})}><Folder size={20}/><span><strong>{ws.root.split('/').pop()}</strong><small>{ws.root}</small></span><span className="workspace-kind">{statusLabel(ws.kind)}</span><Badge value={ws.status}/><ArrowUpRight size={16}/></button>)}</div>
          {spaces&&spaces.length>spaceLimit&&<button className="quiet-button" onClick={()=>setSpaceLimit(spaceLimit+30)}>更多目录（还有 {spaces.length-spaceLimit} 个）</button>}
          {workspaces.isSuccess&&!workspaces.data.length&&<Empty title="从一个工作空间开始">接入现有目录即可创建任务。项目无需安装插件，也不会写入运行日志。</Empty>}
          {page==='workspaces'&&active&&<Suspense fallback={<p className="muted">正在读取生命周期…</p>}><WorkspaceLifecycle key={active.id} workspace={active}/></Suspense>}
          </>}
          {page==='overview'&&workspaces.isSuccess&&<Overview workspace={active} tasks={tasks.data??[]} pick={setTaskId} go={setPage}
            filter={status=>{setTaskView({...initialTaskView,status});setPage('tasks');}} revision={connectionRevision}>
            <TaskList compact key={id} tasks={tasks.data??[]} selected={taskId} onSelect={setTaskId} loading={tasks.isFetching} error={tasks.error} onRetry={()=>void tasks.refetch()}/>
          </Overview>}
        </>}
        {page==='resources'&&workspaces.isSuccess&&<Resources/>}
        {page==='runs'&&(task?<TaskRuns task={task} runs={runs.data} error={runs.error} retry={()=>void runs.refetch()} pick={setTaskId} all={()=>navigate({taskId:''})}/>:id?<RecentRuns id={id} tasks={tasks.data??[]} pick={setTaskId}/>:<Empty title="先选择工作空间">接入目录后查看该空间的运行。</Empty>)}
        {page==='intelligence'&&<><div className="workspace-toolbar"><div><h2>认识这个项目</h2><p className="muted">一键识别源码模块、启动入口和测试方式，无需填写模型参数。</p></div><button className="secondary-button" disabled={!id||scanPending} onClick={()=>{if(id)scan.mutate(id);}}><RefreshCw size={15}/>{scanPending?'正在识别项目…':'一键识别项目'}</button></div><Failure error={scanStates.at(-1)?.error}/>{map.data?<Suspense fallback={<p className="muted">正在加载关系图…</p>}><ProjectGraph key={id} display={projectView} onDisplay={setProjectView} map={map.data} selected={region?.id} onSelect={setRegion} connecting={addWorkspace.isPending} onConnect={root=>addWorkspace.mutate({path:root,kind:'persistent'})}/></Suspense>:<Empty title={scanPending?'正在识别项目':'还没有识别这个项目'}>点击“一键识别项目”即可生成模块、入口和测试概况；只读取本机文件。</Empty>}{!scanPending&&!map.data&&map.error&&!String(map.error.message).includes('还没有项目地图')&&<Failure error={map.error}/>}{id&&<Suspense fallback={<p className="muted">正在读取周期维护…</p>}><SemanticAnalysis key={`semantic/${id}`} workspaceId={id} runtimes={runtimes.data??[]} pick={setTaskId} result={map.data?.semantic.analysis} onTasks={()=>{void cache.invalidateQueries({queryKey:['tasks',id]});navigate({page:'tasks',taskId:''});}}/><details className="advanced-settings"><summary>自动更新与高级设置</summary><MapMaintenance key={id} workspaceId={id} onAutomation={()=>setPage('automation')}/></details></Suspense>}</>}
        {page==='tasks'&&<>{id?<TaskList key={id} view={taskView} onView={setTaskView} tasks={tasks.data??[]} selected={taskId} onSelect={setTaskId} loading={tasks.isFetching} error={tasks.error} onRetry={()=>void tasks.refetch()}/>:<Empty title="先选择工作空间">在“工作空间”中接入本机目录，再创建任务。</Empty>}{task&&<section className="run-panel"><div className="section-title"><h2>实际执行</h2><Badge value={task.status}/></div><p>{task.goal}</p><TaskDefinition task={task} disabled={addTask.isPending} onReuse={()=>reuseTaskDefinition(task)}/><div className="run-controls"><select aria-label="选择 Runtime" value={runtime} disabled={launch.pending} onChange={e=>setRuntime(e.target.value)}><option value="">选择已安装的 Runtime</option>{runtimes.data?.map(rt=><option key={rt.id} value={rt.id} disabled={!rt.available}>{runtimeLabel(rt.id)}{!rt.available?'（不可用）':''}</option>)}</select><RunOptions runtime={runtime} state={runOptions} disabled={launch.pending}/><label className="terminal-opt-in"><input type="checkbox" checked={terminalMode} disabled={launch.pending||selectedRuntime?.capabilities?.terminal_opt_in!==true} onChange={event=>setTerminalMode(event.target.checked)}/>显式启用原生 PTY 交互</label><button className="primary-button" disabled={!selectedRuntime?.available||launch.pending||!!executionBlocker} onClick={()=>launch.mutate({taskId,workspaceId:id!,runtime,...runOptions.parameters,terminal:terminalMode&&selectedRuntime?.capabilities?.terminal_opt_in===true})}>{launch.pending?'执行请求处理中…':'开始执行'}</button></div><p className="hint">执行保留原生 Runtime 的权限与费用规则；退出码不单独证明任务成功。</p>{executionBlocker&&<p className="hint">{executionBlocker}</p>}{launch.pending&&<p className="hint" role="status">请求尚未返回；运行是否开始以执行记录和事件为准。</p>}<Failure error={runtimes.error}/>{runtimes.isError&&<button className="secondary-button" disabled={runtimes.isFetching} onClick={()=>void runtimes.refetch()}>重试读取 Runtime</button>}<Failure error={launch.last?.error}/><Failure error={cancel.last?.error}/><Failure error={recover.last?.error}/>{cancel.last?.status==='success'&&runs.data?.some(run=>run.id===cancel.target?.runId&&['pending','running'].includes(run.status))&&<p className="hint" role="status">取消请求已发送，等待 Runtime 确认；不代表运行已结束。</p>}<Failure error={complete.last?.error}/>{runs.isPending&&<p className="muted" role="status">正在读取执行记录…</p>}<Failure error={runs.error}/>{runs.isError&&<button className="secondary-button" disabled={runs.isFetching} onClick={()=>void runs.refetch()}>重试读取执行记录</button>}{(task.status==='awaiting_acceptance'||(task.status==='running'&&runs.data?.at(-1)?.status==='succeeded'))&&<form onSubmit={event=>submit(event,()=>{if(!complete.pending)complete.mutate({taskId,workspaceId:id!,evidence:{...evidence}});})}><h3>提交目标验收证据</h3><p className="hint">这是调用方验收声明，不代表平台独立验证了产物。请逐项填写实际证据，未验证时保持等待。草稿按任务暂存，切换工作空间、重新连接或刷新页面后清除。</p>{task.acceptance?.map(criterion=><label key={criterion}>{criterion}<textarea required disabled={complete.pending} value={evidence[criterion]??''} onChange={event=>{
          const value=event.target.value;
          setEvidenceDrafts(current=>({...current,[taskId]:{...current[taskId],[criterion]:value}}));
        }}/></label>)}<button className="primary-button" disabled={complete.pending||!task.acceptance?.length||!task.acceptance.every(criterion=>evidence[criterion]?.trim())}>{complete.pending?'提交中…':'提交验收声明'}</button></form>}{runs.data?.map(run=><div className="run-row" key={run.id}><span><strong>{runtimeLabel(run.runtime)}</strong><small>{run.id}</small></span><Badge value={run.status}/><span>退出码 {run.process_exit_code??'未知'}</span><button className="quiet-button" onClick={()=>setTaskId(taskId,run.id)}>查看原始日志</button>{run.result?.terminal===true&&<button className="quiet-button" onClick={()=>setTerminalRun(run.id)}>打开原生终端 / 回放</button>}{['running','pending'].includes(run.status)&&<button className="quiet-button" disabled={cancel.pending} onClick={()=>cancel.mutate({taskId,workspaceId:id!,runId:run.id})}>{cancel.pending?'取消请求中…':'取消'}</button>}{['running','pending'].includes(run.status)&&<button className="quiet-button" disabled={recover.pending} onClick={()=>recoverRun(run)}>{recover.pending?'标记中…':'原宿主已停止，标为未知'}</button>}{(()=>{const blocker=resumeBlocker(run);return blocker===null?<button className="quiet-button" onClick={()=>resumeRun(run)}>恢复此 Session</button>:blocker?<small className="hint">{blocker}</small>:null;})()}{run.result&&Object.keys(run.result).length>0&&<details className="run-receipt"><summary>查看执行请求与收据</summary><p className="hint">execution 记录本次请求，receipt 保留执行器收据；未知模型与账号不作推断。轮次成功仍须提交目标验收证据。</p><pre>{JSON.stringify(run.result,null,2)}</pre></details>}</div>)}{location.runId&&runs.isSuccess&&!logRun&&<Failure error="此运行不属于当前任务或已不可用，未读取日志。"/>}{logRun&&<div className="log-anchor"><Suspense fallback={<p className="muted">正在加载日志查看器…</p>}><RunLogs key={`${taskId}/${logRun}/${connectionRevision}`} taskId={taskId} runId={logRun} onClose={()=>navigate({runId:''})}/></Suspense></div>}{terminalRun&&<Suspense fallback={<p className="muted">正在加载原生终端…</p>}><TerminalPanel key={`${taskId}/${terminalRun}/${connectionRevision}`} taskId={taskId} runId={terminalRun} onClose={()=>setTerminalRun('')}/></Suspense>}</section>}</>}
        {page==='agents'&&<><Suspense fallback={<p className="muted">正在读取组织职责与任职…</p>}><Organization key={id??'all'} workspaceId={id}/></Suspense><h2 className="section-title">可发现的 Runtime</h2><p className="muted">可执行程序存在不等于已认证、已授权或模型可用。</p><Failure error={runtimes.error}/><div className="runtime-list">{runtimes.data?.map(rt=><section className="runtime-row" key={rt.id}><Bot size={22}/><div><h3>{runtimeLabel(rt.id)}</h3>{rt.executable?<details><summary>可执行路径</summary><p>{rt.executable}</p></details>:<p>{rt.reason??'未报告可执行路径'}</p>}<div className="capability-tags">{Object.entries(rt.capabilities??{}).map(([key,value])=><span key={key}>{key}: {String(value)}</span>)}</div></div><Badge value={rt.available?'available':'unavailable'}/></section>)}</div></>}
        {page==='memory'&&(id?<Suspense fallback={<p className="muted">正在读取工作空间记忆…</p>}><Memory key={id} workspaceId={id}/></Suspense>:<Empty title="先选择工作空间">接入目录后，可以检索和管理有来源的工作空间记忆。</Empty>)}
        {page==='changes'&&(id?<Suspense fallback={<p className="muted">正在读取代码变更…</p>}><Changes key={id} workspaceId={id}/></Suspense>:<Empty title="先选择工作空间">代码变更只读取已登记工作空间，不接受任意仓库路径。</Empty>)}
        {page==='extensions'&&<Suspense fallback={<p className="muted">正在读取插件服务…</p>}><Extensions key={id??'user'} workspaceId={id} agentSetup={features.data?.capabilities?.agent_setup?.enabled===true}/></Suspense>}
        {page==='automation'&&<Suspense fallback={<p className="muted">正在读取调度服务…</p>}><Automation key={id} pick={setTaskId} workspaceId={id} runtimes={runtimes.data??[]}/></Suspense>}
        {page==='gateway'&&<Suspense fallback={<p className="muted">正在读取模型调度信息…</p>}>
          <Gateway view={location.view} setView={view=>navigate({view})} advice={<details className="advanced-settings"><summary>高级：任务能力建议</summary><Models/></details>}>
          {workspaces.isSuccess&&<ModelPanel go={setPage} detail revision={connectionRevision} onPick={taskId&&!launch.pending&&runtimes.data?.some(r=>r.id==='orchestra'&&r.available)?target=>{
            setRuntime('orchestra');runOptions.chooseTarget(target);setTerminalMode(false);setTaskId(taskId);
          }:undefined}/>}
          </Gateway>
        </Suspense>}
        {page==='settings'&&features.data?.capabilities?.deployment_report?.enabled&&<Deployment/>}
        {page==='settings'&&<section className="settings-panel"><h2>连接与隐私</h2><dl><dt>API</dt><dd>当前服务的 /api，同源访问</dd><dt>数据</dt><dd>平台集中存储，不向项目写入会话和缓存</dd><dt>遥测</dt><dd>工作台不加载远程字体、CDN 或统计脚本</dd><dt>接管</dt><dd>不会自动修改原生 Agent settings 或权限</dd></dl><p>常规方式：使用本机启动器 <code>praxismesh open</code> 自动登录；刷新不需重复输入，长期 Bearer 不会交给页面。</p><form onSubmit={event=>submit(event,()=>{setAccessToken(accessToken);setToken('');setEvidenceDrafts({});setTaskView(initialTaskView);setConnectionRevision(value=>value+1);void cache.invalidateQueries();})}><label>高级/备用：本机平台访问令牌<input type="password" autoComplete="off" value={accessToken} onChange={e=>setToken(e.target.value)} /></label><p className="hint">仅保存在当前页面内存中；不会写入 URL、浏览器持久存储或发送给外部服务。</p><button className="primary-button">应用当前页面连接</button></form><button className="secondary-button" type="button" onClick={()=>logout.mutate()} disabled={logout.isPending}>退出本页登录</button><Failure error={logout.error}/></section>}
      </main>{['intelligence','tasks'].includes(page)&&<aside className="inspector"><div className="inspector-title">检查器 <span>当前选择</span></div>
        {page==='intelligence'&&region&&map.data?<><div className="inspector-icon"><Network size={24}/></div><h2>{region.path==='.'?'项目说明与配置':region.path}</h2><p>{region.responsibility??region.structure_summary??`已收录 ${region.file_ids.length} 个文件，可在下方查看。`}</p><details className="inspector-evidence"><summary>分析依据</summary><dl><dt>结构来源</dt><dd>{region.understanding==='model_inferred'?'AI 分析，见关联源码':'本机文件扫描'}</dd><dt>风险评估</dt><dd>{region.risk_assessment==='unknown'?'尚未专项评估，不能据此判断低风险':region.risk_assessment}</dd><dt>运行依据</dt><dd>{map.data.semantic.runtime_verified?'已报告验证':'扫描未执行项目命令'}</dd></dl></details><h3>相关文件（{region.file_ids.length}）</h3><ul className="file-list">{region.file_ids.slice(0,fileLimit).map(fileId=>{const file=map.data!.physical.files.find(item=>item.id===fileId);return <li key={fileId}>{file?.path??fileId}<small>{statusLabel(file?.analysis.status)}</small></li>;})}</ul>{region.file_ids.length>fileLimit&&<button className="quiet-button" onClick={()=>setFileLimit(value=>value+100)}>继续显示文件（还有 {region.file_ids.length-fileLimit} 个）</button>}<h3>启动入口</h3>{region.entries.length?region.entries.map((entry,index)=><code key={index}>{entry.command??entry.path??entry.source}</code>):<p>此模块没有声明独立启动命令。</p>}</>
        :task?<><div className="inspector-icon"><ListTodo size={24}/></div><Badge value={task.status}/><h2>{task.goal}</h2><dl><dt>Task</dt><dd>{task.id}</dd><dt>任务片</dt><dd>{task.slice_id}</dd><dt>创建时间</dt><dd>{formatTime(task.created_at)}</dd><dt>费用</dt><dd>{cost===null?'未报告':`$${cost.toFixed(4)}（已报告部分）`}</dd></dl><p className="hint">此处仅显示已选任务的数据，不广播其他任务片的临时上下文。</p></>
        :<><div className="inspector-icon"><Layers size={24}/></div><h2>让工作可见</h2><p>选择一个任务或项目区域，查看它的文件、运行事件与上下文。</p><div className="inspector-note"><span>从这里开始</span><p>项目认知默认展示本机识别结果。点击模块可查看源码清单与启动入口；需要职责解释时，再运行可选的 AI 深入理解。</p></div></>}
      </aside>}</div>{page!=='gateway'&&<Activity pick={setTaskId} events={events} connected={stream} error={streamError}/>}
    </div>
  </div>;
}
