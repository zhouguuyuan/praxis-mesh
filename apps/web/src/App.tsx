import { lazy, Suspense, useCallback, useEffect, useState } from 'react';
import type { FormEvent } from 'react';
import { useMutation, useMutationState, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { LayoutGrid, Folder, Network, ListTodo, Bot, Layers, Database, Timer, Puzzle, Settings, Plus, X, RefreshCw, Moon, Sun, ArrowUpRight, AlertTriangle } from 'lucide-react';
import type { ActivityEvent, ProjectMap, Region, Run, RuntimeInfo, Task, Workspace } from './data';
import { collection, formatTime, mergeEvents, reportedCost, semanticRegions, statusLabel, statusTone } from './data';
import { clearBrowserSession, getAuthenticationError, request, setAccessToken, subscribeEvents } from './api';
import { Activity } from './Activity';
import { TaskList } from './TaskList';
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
const Deployment = lazy(() => import('./Deployment').then(module => ({default: module.Deployment})));
const Changes = lazy(() => import('./Changes').then(module => ({default: module.Changes})));

const pages = [
  ['overview','Overview',LayoutGrid], ['workspaces','Workspaces',Folder], ['intelligence','Project intelligence',Network],
  ['tasks','Tasks',ListTodo], ['agents','Agent',Bot], ['gateway','Gateway',Network],
  ['memory','Memory',Database], ['changes','Code changes',Folder], ['automation','Automation',Timer], ['extensions','Extensions',Puzzle], ['settings','Settings',Settings],
] as const;
type Page = typeof pages[number][0];
type Navigation = {page:Page; workspaceId:string; taskId:string};
type TaskTarget = {taskId:string; workspaceId:string};
type TaskDraft = {
  goal:string; context:string; constraints:string; acceptance:string; sourceTaskId?:string;
  constraintItems?:string[]; acceptanceItems?:string[];
};
const emptyTaskDraft:TaskDraft={goal:'',context:'',constraints:'',acceptance:''};
function taskLines(value:string) {return value.split('\n').map(item=>item.trim()).filter(Boolean);}

function readNavigation(): Navigation {
  const parameters=new URLSearchParams(window.location.search);
  const requested=parameters.get('page')==='models'?'gateway':parameters.get('page');
  return {
    page:pages.find(([key])=>key===requested)?.[0]??'overview',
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
    if(next.page===current.page&&next.workspaceId===current.workspaceId&&next.taskId===current.taskId)return;
    const url=new URL(window.location.href);
    for(const [key,value] of [['page',next.page],['workspace',next.workspaceId],['task',next.taskId]]) {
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
      <Dialog.Title>{title}</Dialog.Title><Dialog.Description className="muted">Operates only on the local platform; native Agent configuration and authorization are not changed.</Dialog.Description>
      <Dialog.Close className="icon-button dialog-close" aria-label="Close" disabled={pending}><X size={18}/></Dialog.Close>{children}
    </Dialog.Content></Dialog.Portal></Dialog.Root>;
}

export default function App() {
  const cache = useQueryClient();
  const [location,navigate] = useNavigation();
  const {page,workspaceId} = location;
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
  const draftError=draft.goal.length>64000||draft.context.length>64000?'Goal and background are each limited to 64000 characters.'
    :taskInput.constraints.length>100||taskInput.acceptance.length>100?'Constraints and acceptance criteria are each limited to 100 items.':'';
  function updateDraft(patch:Partial<TaskDraft>) {
    if(draftWorkspace)setTaskDrafts(current=>({...current,[draftWorkspace.id]:{...(current[draftWorkspace.id]??emptyTaskDraft),...patch}}));
  }
  const [evidence,setEvidence] = useState<Record<string,string>>({});
  const [runtime,setRuntime] = useState('');
  const [terminalMode,setTerminalMode] = useState(false);
  const [terminalRun,setTerminalRun] = useState('');
  const [logRun,setLogRun] = useState('');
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
  const tasks = useQuery({queryKey:['tasks',id],queryFn:async()=>collection<Task>(await request(`/tasks?workspace_id=${encodeURIComponent(id!)}`),'tasks'),enabled:!!id,retry:false});
  const task = tasks.data?.find(item=>item.id===location.taskId);
  const taskId = task?.id??'';
  const runtimes = useQuery({queryKey:['runtimes'],queryFn:async()=>collection<RuntimeInfo>(await request('/runtimes'),'runtimes'),retry:false});
  const selectedRuntime = runtimes.data?.find(item=>item.id===runtime);
  const runOptions=useRunOptions(runtime,taskId,connectionRevision,selectedRuntime?.capabilities?.native_tasks===true);
  const map = useQuery({queryKey:['map',id],queryFn:()=>request<ProjectMap>(`/workspaces/${id}/map`),enabled:!!id && ['overview','intelligence'].includes(page),retry:false});
  const runs = useQuery({queryKey:['runs',taskId],queryFn:async()=>collection<Run>(await request(`/tasks/${taskId}/runs`),'runs'),enabled:!!taskId,retry:false});

  const addWorkspace = useMutation({mutationFn:(input:{path:string;kind:string})=>request<Workspace>('/workspaces',{method:'POST',body:JSON.stringify(input)}),
    onSuccess:(workspace)=>{
      cache.setQueryData<Workspace[]>(['workspaces'],current=>[workspace,...(current??[]).filter(item=>item.id!==workspace.id)]);
      navigate({page:'intelligence',workspaceId:workspace.id,taskId:''});setPath('');setWorkspaceDialog(false);
      void cache.invalidateQueries({queryKey:['workspaces']});
      scan.mutate(workspace.id);
    }});
  const addTask = useMutation({mutationFn:(input:typeof taskInput)=>request<Task>('/tasks',{method:'POST',body:JSON.stringify(input)}),
    onSuccess:(task)=>{
      cache.setQueryData<Task[]>(['tasks',task.workspace_id],current=>[...(current??[]).filter(item=>item.id!==task.id),task]);
      setTaskDrafts(current=>({...current,[task.workspace_id]:emptyTaskDraft}));setTaskDialog(false);
      navigate({page:'tasks',workspaceId:task.workspace_id,taskId:task.id});
      void cache.invalidateQueries({queryKey:['tasks',task.workspace_id]});
    }});
  function refreshTask(target:TaskTarget) {
    return Promise.all([
      cache.invalidateQueries({queryKey:['runs',target.taskId]}),
      cache.invalidateQueries({queryKey:['tasks',target.workspaceId]}),
    ]);
  }
  const launch = useMutation({mutationKey:['task-launch',taskId],
    mutationFn:(target:TaskTarget&{runtime:string;terminal:boolean;execution_mode?:'managed'|'native';channel?:string;model?:string;timeout?:number;session_id?:string})=>request(`/tasks/${target.taskId}/runs`,{method:'POST',body:JSON.stringify({runtime:target.runtime,terminal:target.terminal,...(target.session_id?{session_id:target.session_id}:{}),...(target.execution_mode?{execution_mode:target.execution_mode}:{}),...(target.channel?{channel:target.channel}:{}),...(target.model?{model:target.model}:{}),...(target.timeout!==undefined?{timeout:target.timeout}:{})})}),
    onSuccess:(_data,target)=>refreshTask(target)});
  const complete = useMutation({mutationKey:['task-complete',taskId],
    mutationFn:(target:TaskTarget&{evidence:Record<string,string>})=>request(`/tasks/${target.taskId}/complete`,{method:'POST',body:JSON.stringify({evidence:target.evidence})}),
    onSuccess:(_data,target)=>cache.invalidateQueries({queryKey:['tasks',target.workspaceId]})});
  const scan = useMutation({mutationKey:['map-scan',id],
    mutationFn:(workspaceId:string)=>request<ProjectMap>(`/workspaces/${workspaceId}/scan`,{method:'POST'}),
    onSuccess:(data,workspaceId)=>cache.setQueryData(['map',workspaceId],data)});
  const cancel = useMutation({mutationKey:['run-cancel',taskId],
    mutationFn:(target:TaskTarget&{runId:string})=>request(`/runs/${target.runId}/cancel`,{method:'POST'}),
    onSuccess:(_data,target)=>refreshTask(target)});
  const recover = useMutation({mutationKey:['run-recover',taskId],
    mutationFn:(target:TaskTarget&{runId:string})=>request<Run>(`/tasks/${target.taskId}/runs/${target.runId}/recover`,{method:'POST',body:JSON.stringify({owner_stopped:true})}),
    onSuccess:(_data,target)=>refreshTask(target)});
  const recoverStates = useMutationState({filters:{mutationKey:['run-recover',taskId],exact:true}});
  const recoverPending = recoverStates.some(state=>state.status==='pending');
  const launchStates = useMutationState({filters:{mutationKey:['task-launch',taskId],exact:true}});
  const completeStates = useMutationState({filters:{mutationKey:['task-complete',taskId],exact:true}});
  const cancelStates = useMutationState({filters:{mutationKey:['run-cancel',taskId],exact:true}});
  const scanStates = useMutationState({filters:{mutationKey:['map-scan',id],exact:true}});
  const launchPending = launchStates.some(state=>state.status==='pending');
  const completePending = completeStates.some(state=>state.status==='pending');
  const cancelPending = cancelStates.some(state=>state.status==='pending');
  const scanPending = scanStates.some(state=>state.status==='pending');
  const lastCancel = cancelStates.at(-1);
  const cancelledRunId = (lastCancel?.variables as {runId:string}|undefined)?.runId;
  const logout = useMutation({
    mutationFn:()=>request<{authenticated:boolean}>('/auth/logout',{method:'POST'}),
    onSettled:()=>{
      clearBrowserSession();
      setAccessToken('');
      setToken('');
      navigate({page:'overview',workspaceId:'',taskId:''},true);setEvents([]);
      setTaskDrafts({});setDraftWorkspace(undefined);setTaskDialog(false);
      cache.clear();
      setConnectionRevision(value=>value+1);
    },
  });

  useEffect(()=>{
    const theme=dark?'dark':'light';
    document.documentElement.dataset.theme=theme;
    try {window.localStorage.setItem('praxismesh-workbench-theme',theme);} catch { /* Theme switching still works on this page when storage is unavailable. */ }
  },[dark]);
  useEffect(()=>{
    if(workspaces.isSuccess&&!workspaceId&&workspaces.data[0])navigate({workspaceId:workspaces.data[0].id},true);
  },[workspaces.isSuccess,workspaces.data,workspaceId,navigate]);
  useEffect(()=>{setRegion(undefined);},[id]);
  useEffect(()=>{setEvidence({});setTerminalRun('');setLogRun('');},[taskId]);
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

  const cost = reportedCost(events);
  const title = pages.find(item=>item[0]===page)?.[1];
  useEffect(()=>{document.title=`${title} · PraxisMesh`;},[title]);
  const executionBlocker = !runs.isSuccess ? 'Read run records before starting execution.'
    : runs.data.some(run=>['pending','running'].includes(run.status)) ? 'This task already has an active run; check the run records to avoid duplicate execution.'
    : task&&['succeeded','done','failed','cancelled'].includes(task.status) ? 'This task is finished; failed or cancelled tasks can only be resumed explicitly from a run record with a Session. For accepted successes, create a new task.' : runOptions.blocker;
  const activeRun = runs.data?.some(run=>['pending','running'].includes(run.status)) ?? true;
  function resumeBlocker(run:Run) {
    const info = runtimes.data?.find(item=>item.id===run.runtime);
    if (!run.session_id) return '';
    if (!runs.isSuccess || activeRun || launchPending || !task || ['succeeded','done'].includes(task.status)) return '';
    if (!info?.available) return `${run.runtime} is unavailable; this Session cannot be resumed.`;
    if (info.capabilities?.resume !== true) return `${run.runtime} has not declared Session resume support.`;
    return null;
  }
  function resumeRun(run:Run) {
    if (resumeBlocker(run)!==null || !id) return;
    if (!window.confirm(`Use ${run.runtime} to resume native Session ${run.session_id} and create a new Run.\nThis calls the native Runtime and may use quota; it never retries automatically or marks the task complete. Continue?`)) return;
    launch.mutate({taskId,workspaceId:id,runtime:run.runtime,terminal:false,session_id:run.session_id});
  }
  function recoverRun(run:Run) {
    if (!id || recoverPending) return;
    if (!window.confirm('Continue only if you have confirmed the original host process has stopped.\nThe platform only marks this Run as “unknown” and releases the task; it does not end the native process, clean up side effects or re-execute.\nIf the original process is still running in another terminal, stop it there first. Continue?')) return;
    recover.mutate({taskId,workspaceId:id,runId:run.id});
  }
  function reuseTaskDefinition(source:Task) {
    if(!active||source.workspace_id!==active.id||addTask.isPending)return;
    const previous=taskDrafts[active.id];
    if(previous&&(previous.goal||previous.context||previous.constraints||previous.acceptance)
        &&!window.confirm('This workspace already has an unsubmitted draft. Replace it with the current task definition?'))return;
    setDraftWorkspace(active);
    setTaskDrafts(current=>({...current,[active.id]:{goal:source.goal,context:source.context??'',
      constraints:(source.constraints??[]).join('\n'),acceptance:(source.acceptance??[]).join('\n'),
      constraintItems:source.constraints??[],acceptanceItems:source.acceptance??[],sourceTaskId:source.id}}));
    addTask.reset();setTaskDialog(true);
  }
  function setPage(value:Page) {navigate({page:value});}
  function setTaskId(value:string) {navigate({workspaceId:id??'',taskId:value});}
  function selectWorkspace(value:string) {navigate({workspaceId:value,taskId:''});setRegion(undefined);}
  function submit(event:FormEvent,action:()=>void){event.preventDefault();action();}

  return <div className="app-shell">
    <aside className="navigation"><a className="brand" aria-label="PraxisMesh overview" href="#" onClick={event=>{event.preventDefault();setPage('overview');}}><span className="brand-symbol"><svg viewBox="0 0 48 48" aria-hidden="true"><path fill="none" stroke="currentColor" strokeWidth="3" d="M5 14L24 3L43 14V34L24 45L5 34ZM5 14L24 25L43 14M24 25V45M5 34L24 23L43 34M24 3V23"/><path fill="currentColor" d="M5 14L24 3L43 14L24 25Z" opacity=".38"/></svg></span><span><svg className="type-art" viewBox="-6 -413 2790 427" aria-hidden="true"><path fill="currentColor" d="M112 -304V-197H141Q177 -197 191 -209Q205 -221 205 -250Q205 -280 191 -292Q177 -304 141 -304ZM40 -365H138Q214 -365 247 -338Q280 -311 280 -250Q280 -190 247 -163Q214 -136 138 -136H112V0H40Z
M561 -198Q549 -209 534 -214Q518 -219 499 -219Q476 -219 459 -212Q442 -204 433 -188Q427 -179 425 -166Q423 -153 423 -126V0H351V-273H423V-231Q433 -254 455 -267Q477 -280 506 -280Q520 -280 534 -276Q548 -273 561 -266Z
M731 -128Q691 -128 675 -118Q659 -108 659 -83Q659 -64 670 -53Q681 -42 700 -42Q728 -42 744 -64Q760 -85 760 -124V-128ZM831 -156V0H760V-31Q747 -12 726 -3Q706 7 682 7Q635 7 609 -18Q583 -42 583 -86Q583 -134 614 -157Q645 -180 710 -180H760V-192Q760 -209 747 -218Q734 -227 710 -227Q684 -227 660 -221Q636 -214 610 -200V-261Q634 -271 658 -275Q683 -280 710 -280Q777 -280 804 -253Q831 -226 831 -156Z
M1120 -273 1028 -143 1128 0H1044L990 -92L937 0H854L955 -143L862 -273H945L990 -192L1036 -273Z
M1174 -273H1316V-55H1405V0H1155V-55H1244V-219H1174ZM1244 -406H1316V-323H1244Z
M1642 -265V-202Q1622 -215 1601 -222Q1580 -228 1558 -228Q1534 -228 1522 -221Q1510 -214 1510 -200Q1510 -181 1562 -169L1565 -168L1585 -163Q1624 -154 1642 -133Q1661 -113 1661 -77Q1661 -35 1633 -14Q1605 7 1550 7Q1525 7 1499 3Q1473 -1 1447 -10V-73Q1470 -59 1495 -52Q1519 -45 1542 -45Q1567 -45 1580 -52Q1593 -60 1593 -73Q1593 -87 1584 -94Q1575 -102 1541 -110L1521 -115Q1480 -124 1461 -144Q1442 -163 1442 -197Q1442 -236 1471 -258Q1499 -280 1551 -280Q1574 -280 1597 -276Q1620 -272 1642 -265Z
M1701 -365H1767L1830 -179L1894 -365H1960V0H1914V-322L1849 -130H1812L1747 -322V0H1701Z
M2232 -148V-126H2037V-125Q2037 -80 2060 -55Q2084 -31 2126 -31Q2148 -31 2171 -38Q2195 -45 2221 -59V-14Q2196 -3 2172 2Q2148 7 2126 7Q2062 7 2026 -31Q1990 -69 1990 -136Q1990 -202 2025 -241Q2061 -280 2119 -280Q2171 -280 2202 -245Q2232 -209 2232 -148ZM2187 -161Q2186 -201 2168 -221Q2150 -242 2117 -242Q2085 -242 2064 -220Q2043 -199 2039 -161Z
M2478 -264V-220Q2458 -231 2439 -237Q2419 -242 2399 -242Q2369 -242 2354 -233Q2339 -223 2339 -202Q2339 -184 2350 -175Q2361 -166 2406 -157L2424 -154Q2457 -148 2474 -129Q2492 -110 2492 -79Q2492 -39 2463 -16Q2434 7 2383 7Q2363 7 2340 3Q2318 -1 2292 -10V-56Q2317 -43 2340 -37Q2363 -31 2384 -31Q2414 -31 2430 -43Q2446 -55 2446 -76Q2446 -108 2386 -120L2384 -120L2368 -124Q2329 -131 2311 -149Q2293 -167 2293 -198Q2293 -237 2320 -259Q2346 -280 2396 -280Q2418 -280 2438 -276Q2458 -272 2478 -264Z
M2777 -169V0H2732V-169Q2732 -206 2719 -224Q2706 -241 2678 -241Q2647 -241 2630 -219Q2613 -196 2613 -155V0H2568V-380H2613V-232Q2625 -256 2645 -268Q2666 -280 2694 -280Q2736 -280 2756 -253Q2777 -225 2777 -169Z"/></svg></span></a>
      <nav aria-label="Main navigation">{pages.map(([key,label,Icon])=><button key={key} aria-label={label} title={label} className={page===key?'active':''} aria-current={page===key?'page':undefined} onClick={()=>setPage(key)}><Icon size={17}/><span>{label}</span></button>)}</nav>
      <div className="nav-footer"><span><i className="indicator"/>No telemetry by default</span><button className="icon-button" onClick={()=>setDark(!dark)} aria-label={dark?'Switch to light theme':'Switch to dark theme'}>{dark?<Sun size={17}/>:<Moon size={17}/>}</button></div>
    </aside>
    <div className="workspace-shell"><header className="topbar"><div className="breadcrumb"><span>Workbench</span><span>/</span><strong>{title}</strong></div>
      <div className="top-actions"><span className="connection"><i className={`indicator ${workspaces.isSuccess?'good':''}`}/>{workspaces.isSuccess?'Local platform connected':'Platform disconnected'}</span><button className="icon-button" aria-label="Refresh data" onClick={()=>void cache.invalidateQueries()}><RefreshCw size={16}/></button>
        <PanelDialog title="Create task" open={taskDialog} onOpenChange={open=>{setTaskDialog(open);if(open){setDraftWorkspace(active);addTask.reset();}}} pending={addTask.isPending} button={<button className="primary-button" disabled={!active||!workspaces.isSuccess}><Plus size={15}/>New task</button>}>
          <form onSubmit={event=>submit(event,()=>{if(!addTask.isPending&&taskInput.workspace_id&&taskInput.goal&&taskInput.acceptance.length&&!draftError)addTask.mutate(taskInput);})}>
            <fieldset className="dialog-fields" disabled={addTask.isPending}>
              <p className="hint">Task workspace:{draftWorkspace?.root}</p>
              {draft.sourceTaskId&&<p className="hint">Definition from {draft.sourceTaskId}; only the text is reused. Roles, dependencies, Sessions, receipts, memory and acceptance claims are not copied. The new task still requires explicit execution.</p>}
              <label htmlFor="task-draft-goal">Task goal</label><textarea id="task-draft-goal" value={draft.goal} onChange={e=>updateDraft({goal:e.target.value})} required maxLength={64000} placeholder="Describe the work and a verifiable outcome"/>
              <label htmlFor="task-draft-context">Background (optional)</label><textarea id="task-draft-context" value={draft.context} onChange={e=>updateDraft({context:e.target.value})} maxLength={64000} placeholder="Symptoms, relevant files and existing findings; never enter credentials"/>
              <label htmlFor="task-draft-constraints">Constraints (one per line, optional)</label><textarea id="task-draft-constraints" value={draft.constraints} onChange={e=>updateDraft({constraints:e.target.value,constraintItems:undefined})} placeholder="For example: preserve uncommitted changes; leave production configuration unchanged"/>
              <label htmlFor="task-draft-acceptance">Acceptance criteria (one per line)</label><textarea id="task-draft-acceptance" value={draft.acceptance} onChange={e=>updateDraft({acceptance:e.target.value,acceptanceItems:undefined})} required placeholder="Explain how to check the outcome; an exit code is not acceptance"/>
              <p className="hint">Context and constraints are passed with the task to the selected Runtime without expanding native permissions. This only creates the goal and does not call a model immediately. Unsubmitted drafts are kept per workspace in this page’s memory and are lost on reload.</p>
              {draft.acceptanceItems?.some(item=>item.includes('\n'))||draft.constraintItems?.some(item=>item.includes('\n'))?<p className="hint">The original definition contains multi-line items; unedited lists stay as they are. Once a list is edited, it is parsed as one item per line.</p>:null}
              <Failure error={draftError||addTask.error}/><button className="primary-button" disabled={!taskInput.workspace_id||!taskInput.goal||!taskInput.acceptance.length||!!draftError}>{addTask.isPending?'Creating…':'Create task'}</button>
            </fieldset>
          </form>
        </PanelDialog>
      </div></header>
      <div className={`work-area ${!['intelligence','tasks'].includes(page)?'gateway-work-area':''}`}><main>
        <div className="page-heading"><div><h1>{title}</h1><p>{page==='gateway'?'View explicitly connected local gateways; this page is not execution authorization for projects or tasks.':active ? active.root : 'Start in any directory without deploying a framework into the project.'}</p></div>
          {page!=='gateway'&&<select aria-label="Select workspace" value={id??''} onChange={e=>selectWorkspace(e.target.value)}><option value="" disabled>Select workspace</option>{workspaces.data?.map(ws=><option value={ws.id} key={ws.id}>{ws.root.split('/').pop()} / {statusLabel(ws.kind)}</option>)}</select>}</div>
        <Failure error={authenticationError}/>
        {!workspaceDialog&&<Failure error={addWorkspace.error}/>}
        {workspaces.isSuccess&&workspaceId&&!active&&<>
          <Failure error="This workspace is unavailable; it may have been removed or its link is broken."/>
          <button className="secondary-button" onClick={()=>navigate({page:workspaces.data[0]?page:'workspaces',workspaceId:workspaces.data[0]?.id??'',taskId:''})}>Return to an available workspace</button>
        </>}
        {page==='tasks'&&id&&tasks.isSuccess&&location.taskId&&!task&&<Failure error="This task is not in the current workspace; it may have been removed or the link does not match."/>}
        {workspaces.isPending&&<p className="muted" role="status">Connecting to the local platform…</p>}
        <Failure error={authenticationError ? undefined : workspaces.error}/>
        {workspaces.isError&&<button className="secondary-button" disabled={workspaces.isFetching} onClick={()=>void workspaces.refetch()}>Retry platform connection</button>}
        {(page==='overview'||page==='workspaces') && <div className={page==='overview' && active ? 'overview-grid' : undefined}>
          <section className="workspace-index">
          <div className="workspace-toolbar"><h2>{page==='overview'?'Continue working':'Registered workspaces'}</h2><PanelDialog title="Connect workspace" open={workspaceDialog} onOpenChange={open=>{setWorkspaceDialog(open);if(open)addWorkspace.reset();}} pending={addWorkspace.isPending} button={<button className="secondary-button"><Plus size={15}/>Connect directory</button>}>
            <form onSubmit={event=>submit(event,()=>{if(!addWorkspace.isPending&&path.trim())addWorkspace.mutate({path:path.trim(),kind:workspaceKind});})}>
              <fieldset className="dialog-fields" disabled={addWorkspace.isPending}>
                <label>Absolute local path<input value={path} onChange={e=>setPath(e.target.value)} required placeholder="/path/to/workspace"/></label>
                <label>Workspace policy<select aria-label="Workspace policy" value={workspaceKind} onChange={event=>setWorkspaceKind(event.target.value)}><option value="persistent">Persistent project</option><option value="temporary">Temporary work</option><option value="external">External workspace (access outside its root denied by default)</option></select></label>
                <p className="hint">The project structure is scanned automatically after connecting. Source files are not copied, moved or deleted, and no model is called.</p>
                <Failure error={addWorkspace.error}/><button className="primary-button" disabled={!path.trim()}>{addWorkspace.isPending?'Registering…':`Register ${statusLabel(workspaceKind).toLowerCase()} workspace`}</button>
              </fieldset>
            </form>
          </PanelDialog></div>
          <div className="workspace-list">{workspaces.data?.map(ws=><button className={`workspace-row ${ws.id===id?'selected':''}`} key={ws.id} onClick={()=>navigate({page:'intelligence',workspaceId:ws.id,taskId:''})}><Folder size={20}/><span><strong>{ws.root.split('/').pop()}</strong><small>{ws.root}</small></span><span className="workspace-kind">{statusLabel(ws.kind)}</span><Badge value={ws.status}/><ArrowUpRight size={16}/></button>)}</div>
          {workspaces.isSuccess&&!workspaces.data.length&&<Empty title="Start with a workspace">Connect an existing directory to start creating tasks. The project needs no plugins, and no run logs are written into it.</Empty>}
          {page==='workspaces'&&active&&<Suspense fallback={<p className="muted">Reading lifecycle…</p>}><WorkspaceLifecycle key={active.id} workspace={active}/></Suspense>}
          </section>
          {page==='overview'&&active&&<section className="overview-tasks"><div className="section-title"><h2>Current tasks</h2><button className="quiet-button" onClick={()=>setPage('tasks')}>View tasks</button></div><TaskList key={id} tasks={tasks.data??[]} selected={taskId} onSelect={value=>navigate({page:'tasks',workspaceId:id??'',taskId:value})} loading={tasks.isFetching} error={tasks.error} onRetry={()=>void tasks.refetch()}/></section>}
        </div>}
        {page==='intelligence'&&<><div className="workspace-toolbar"><div><h2>Understand this project</h2><p className="muted">Scan source modules, entry points and test commands in one click, without filling in model parameters.</p></div><button className="secondary-button" disabled={!id||scanPending} onClick={()=>{if(id)scan.mutate(id);}}><RefreshCw size={15}/>{scanPending?'Scanning project…':'Scan project'}</button></div><Failure error={scanStates.at(-1)?.error}/>{map.data?<Suspense fallback={<p className="muted">Loading graph…</p>}><ProjectGraph map={map.data} selected={region?.id} onSelect={setRegion} connecting={addWorkspace.isPending} onConnect={root=>addWorkspace.mutate({path:root,kind:'persistent'})}/></Suspense>:<Empty title={scanPending?'Scanning project':'This project has not been scanned'}>Click “Scan project” to generate an overview of modules, entry points and tests; only local files are read.</Empty>}{!scanPending&&!map.data&&map.error&&!String(map.error.message).includes('No project map yet')&&<Failure error={map.error}/>}{id&&<Suspense fallback={<p className="muted">Reading scheduled maintenance…</p>}><SemanticAnalysis key={`semantic/${id}`} workspaceId={id} runtimes={runtimes.data??[]} onTasks={()=>{void cache.invalidateQueries({queryKey:['tasks',id]});navigate({page:'tasks',taskId:''});}}/><details className="advanced-settings"><summary>Automatic updates and advanced settings</summary><MapMaintenance key={id} workspaceId={id} onAutomation={()=>setPage('automation')}/></details></Suspense>}</>}
        {page==='tasks'&&<>{id?<TaskList key={id} tasks={tasks.data??[]} selected={taskId} onSelect={setTaskId} loading={tasks.isFetching} error={tasks.error} onRetry={()=>void tasks.refetch()}/>:<Empty title="Select a workspace first">Connect a local directory under Workspaces, then create a task.</Empty>}{task&&<section className="run-panel"><div className="section-title"><h2>Execution</h2><Badge value={task.status}/></div><p>{task.goal}</p><TaskDefinition task={task} disabled={addTask.isPending} onReuse={()=>reuseTaskDefinition(task)}/><div className="run-controls"><select aria-label="Select Runtime" value={runtime} disabled={launchPending} onChange={e=>setRuntime(e.target.value)}><option value="">Select an installed Runtime</option>{runtimes.data?.map(rt=><option key={rt.id} value={rt.id} disabled={!rt.available}>{rt.id}{!rt.available?' (unavailable)':''}</option>)}</select><RunOptions runtime={runtime} state={runOptions} disabled={launchPending}/><label className="terminal-opt-in"><input type="checkbox" checked={terminalMode} disabled={launchPending||selectedRuntime?.capabilities?.terminal_opt_in!==true} onChange={event=>setTerminalMode(event.target.checked)}/>Explicitly enable native PTY interaction</label><button className="primary-button" disabled={!selectedRuntime?.available||launchPending||!!executionBlocker} onClick={()=>launch.mutate({taskId,workspaceId:id!,runtime,...runOptions.parameters,terminal:terminalMode&&selectedRuntime?.capabilities?.terminal_opt_in===true})}>{launchPending?'Processing execution request…':'Start execution'}</button></div><p className="hint">Execution keeps the native Runtime’s permission and cost rules; an exit code alone does not prove the task succeeded.</p>{executionBlocker&&<p className="hint">{executionBlocker}</p>}{launchPending&&<p className="hint" role="status">The request has not returned yet; whether the run started is determined by run records and events.</p>}<Failure error={runtimes.error}/>{runtimes.isError&&<button className="secondary-button" disabled={runtimes.isFetching} onClick={()=>void runtimes.refetch()}>Retry reading Runtimes</button>}<Failure error={launchStates.at(-1)?.error}/><Failure error={lastCancel?.error}/><Failure error={recoverStates.at(-1)?.error}/>{lastCancel?.status==='success'&&runs.data?.some(run=>run.id===cancelledRunId&&['pending','running'].includes(run.status))&&<p className="hint" role="status">Cancellation request sent; waiting for the Runtime to confirm. This does not mean the run has ended.</p>}<Failure error={completeStates.at(-1)?.error}/>{runs.isPending&&<p className="muted" role="status">Reading run records…</p>}<Failure error={runs.error}/>{runs.isError&&<button className="secondary-button" disabled={runs.isFetching} onClick={()=>void runs.refetch()}>Retry reading run records</button>}{(task.status==='awaiting_acceptance'||(task.status==='running'&&runs.data?.at(-1)?.status==='succeeded'))&&<form onSubmit={event=>submit(event,()=>{if(!completePending)complete.mutate({taskId,workspaceId:id!,evidence:{...evidence}});})}><h3>Submit goal acceptance evidence</h3><p className="hint">This is the caller’s acceptance claim; it does not mean the platform independently verified the deliverable. Enter actual evidence for each item and keep waiting if anything is unverified.</p>{task.acceptance?.map(criterion=><label key={criterion}>{criterion}<textarea required disabled={completePending} value={evidence[criterion]??''} onChange={event=>setEvidence(current=>({...current,[criterion]:event.target.value}))}/></label>)}<button className="primary-button" disabled={completePending||!task.acceptance?.length||!task.acceptance.every(criterion=>evidence[criterion]?.trim())}>{completePending?'Submitting…':'Submit acceptance claim'}</button></form>}{runs.data?.map(run=><div className="run-row" key={run.id}><span><strong>{run.runtime}</strong><small>{run.id}</small></span><Badge value={run.status}/><span>Exit code {run.process_exit_code??'Unknown'}</span><button className="quiet-button" onClick={()=>setLogRun(run.id)}>View raw logs</button>{run.result?.terminal===true&&<button className="quiet-button" onClick={()=>setTerminalRun(run.id)}>Open native terminal / replay</button>}{['running','pending'].includes(run.status)&&<button className="quiet-button" disabled={cancelPending} onClick={()=>cancel.mutate({taskId,workspaceId:id!,runId:run.id})}>{cancelPending?'Requesting cancellation…':'Cancel'}</button>}{['running','pending'].includes(run.status)&&<button className="quiet-button" disabled={recoverPending} onClick={()=>recoverRun(run)}>{recoverPending?'Marking…':'Original host stopped; mark unknown'}</button>}{(()=>{const blocker=resumeBlocker(run);return blocker===null?<button className="quiet-button" onClick={()=>resumeRun(run)}>Resume this Session</button>:blocker?<small className="hint">{blocker}</small>:null;})()}{run.result&&Object.keys(run.result).length>0&&<details className="run-receipt"><summary>View execution request and receipt</summary><p className="hint">execution records this request and receipt keeps the executor receipt; unknown models and accounts are not inferred. A successful turn still requires submitting goal acceptance evidence.</p><pre>{JSON.stringify(run.result,null,2)}</pre></details>}</div>)}{logRun&&<Suspense fallback={<p className="muted">Loading log viewer…</p>}><RunLogs key={`${taskId}/${logRun}/${connectionRevision}`} taskId={taskId} runId={logRun} onClose={()=>setLogRun('')}/></Suspense>}{terminalRun&&<Suspense fallback={<p className="muted">Loading native terminal…</p>}><TerminalPanel key={`${taskId}/${terminalRun}/${connectionRevision}`} taskId={taskId} runId={terminalRun} onClose={()=>setTerminalRun('')}/></Suspense>}</section>}</>}
        {page==='agents'&&<><Suspense fallback={<p className="muted">Reading responsibilities and assignments…</p>}><Organization key={id??'all'} workspaceId={id}/></Suspense><h2 className="section-title">Discoverable Runtimes</h2><p className="muted">An executable being present does not prove authentication, authorization or model availability.</p><Failure error={runtimes.error}/><div className="runtime-list">{runtimes.data?.map(rt=><section className="runtime-row" key={rt.id}><Bot size={22}/><div><h3>{rt.id}</h3><p>{rt.executable??rt.reason??'Executable path not reported'}</p><div className="capability-tags">{Object.entries(rt.capabilities??{}).map(([key,value])=><span key={key}>{key}: {String(value)}</span>)}</div></div><Badge value={rt.available?'available':'unavailable'}/></section>)}</div></>}
        {page==='memory'&&(id?<Suspense fallback={<p className="muted">Reading workspace memory…</p>}><Memory key={id} workspaceId={id}/></Suspense>:<Empty title="Select a workspace first">After connecting a directory, you can search and manage sourced workspace memory.</Empty>)}
        {page==='changes'&&(id?<Suspense fallback={<p className="muted">Reading code changes…</p>}><Changes key={id} workspaceId={id}/></Suspense>:<Empty title="Select a workspace first">Code changes are read only from registered workspaces; arbitrary repository paths are not accepted.</Empty>)}
        {page==='extensions'&&<Suspense fallback={<p className="muted">Reading plugin services…</p>}><Extensions key={id??'user'} workspaceId={id}/></Suspense>}
        {page==='automation'&&<Suspense fallback={<p className="muted">Reading scheduler service…</p>}><Automation key={id} workspaceId={id} runtimes={runtimes.data??[]}/></Suspense>}
        {page==='gateway'&&<Suspense fallback={<p className="muted">Reading gateway snapshot…</p>}><Gateway/><details className="advanced-settings"><summary>Advanced: task capability suggestions</summary><Models/></details></Suspense>}
        {page==='settings'&&<Suspense fallback={<p>Reading deployment status…</p>}><Deployment key={connectionRevision}/></Suspense>}
        {page==='settings'&&<section className="settings-panel"><h2>Connection and privacy</h2><dl><dt>API</dt><dd>Same-origin /api on the current service</dd><dt>Data</dt><dd>Central platform storage; no sessions or caches written into projects</dd><dt>Telemetry</dt><dd>The workbench loads no remote fonts, CDNs or analytics scripts</dd><dt>Control</dt><dd>Never modifies native Agent settings or permissions automatically</dd></dl><p>Recommended: use the local launcher <code>praxismesh open</code> to sign in automatically; reloading needs no re-entry, and the long-lived Bearer token is never handed to the page.</p><form onSubmit={event=>submit(event,()=>{setAccessToken(accessToken);setConnectionRevision(value=>value+1);void cache.invalidateQueries();})}><label>Advanced / fallback: local platform access token<input type="password" autoComplete="off" value={accessToken} onChange={e=>setToken(e.target.value)} /></label><p className="hint">Kept only in this page’s memory; never written to the URL or persistent browser storage, or sent to external services.</p><button className="primary-button">Apply connection to this page</button></form><button className="secondary-button" type="button" onClick={()=>logout.mutate()} disabled={logout.isPending}>Sign out of this page</button><Failure error={logout.error}/></section>}
      </main>{['intelligence','tasks'].includes(page)&&<aside className="inspector"><div className="inspector-title">Inspector <span>Current selection</span></div>
        {page==='intelligence'&&region&&map.data?<><div className="inspector-icon"><Network size={24}/></div><h2>{region.path==='.'?'Project documentation and configuration':region.path}</h2><p>{region.responsibility??region.structure_summary??`Indexed ${region.file_ids.length} files, listed below.`}</p><details className="inspector-evidence"><summary>Analysis evidence</summary><dl><dt>Structure source</dt><dd>{region.understanding==='model_inferred'?'AI analysis; see linked source':'Local file scan'}</dd><dt>Risk assessment</dt><dd>{region.risk_assessment==='unknown'?'Not specifically assessed; low risk cannot be inferred':region.risk_assessment}</dd><dt>Runtime evidence</dt><dd>{map.data.semantic.runtime_verified?'Verification reported':'The scan did not execute project commands'}</dd></dl></details><h3>Related files ({region.file_ids.length})</h3><ul className="file-list">{region.file_ids.slice(0,fileLimit).map(fileId=>{const file=map.data!.physical.files.find(item=>item.id===fileId);return <li key={fileId}>{file?.path??fileId}<small>{statusLabel(file?.analysis.status)}</small></li>;})}</ul>{region.file_ids.length>fileLimit&&<button className="quiet-button" onClick={()=>setFileLimit(value=>value+100)}>Show more files ( {region.file_ids.length-fileLimit}  remaining)</button>}<h3>Entry points</h3>{region.entries.length?region.entries.map((entry,index)=><code key={index}>{entry.command??entry.path??entry.source}</code>):<p>This module declares no standalone start command.</p>}</>
        :task?<><div className="inspector-icon"><ListTodo size={24}/></div><Badge value={task.status}/><h2>{task.goal}</h2><dl><dt>Task</dt><dd>{task.id}</dd><dt>Task slice</dt><dd>{task.slice_id}</dd><dt>Created</dt><dd>{formatTime(task.created_at)}</dd><dt>Cost</dt><dd>{cost===null?'Not reported':`$${cost.toFixed(4)} (reported portion)`}</dd></dl><p className="hint">Only the selected task’s data is shown here; temporary context from other task slices is not broadcast.</p></>
        :<><div className="inspector-icon"><Layers size={24}/></div><h2>Make work visible</h2><p>Select a task or project region to see its files, run events and context.</p><div className="inspector-note"><span>Start here</span><p>Project intelligence shows local scan results by default. Click a module to see its source files and entry points; run the optional AI deep analysis when you need responsibilities explained.</p></div></>}
      </aside>}</div>{page!=='gateway'&&<Activity events={events} connected={stream} error={streamError}/>}
    </div>
  </div>;
}
