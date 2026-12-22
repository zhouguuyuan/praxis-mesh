import { useEffect, useRef, useState } from 'react';
import * as Dialog from '@radix-ui/react-dialog';
import { useQuery } from '@tanstack/react-query';
import { ArrowRight, BellRing, Blocks, Bot, CheckCheck, ChevronDown, ChevronRight, CircuitBoard, Cpu, Folder, GitCompareArrows, History, LayoutGrid, ListTodo, Moon, Network, Orbit, Puzzle, Search, Settings, Sun, Timer, X } from 'lucide-react';
import type { Run, Task, Workspace } from './data';
import { formatTime, runtimeLabel, statusLabel, statusTone } from './data';
import { request } from './api';
import { useExecutionTargets } from './RunOptions';
import { poolLabel, serviceHint, statusText, useGateway } from './gatewayData';
import { Resources } from './Resources';

export const pages = [
  ['overview','概览',LayoutGrid], ['tasks','任务',ListTodo], ['runs','运行记录',History],
  ['workspaces','工作空间',Folder], ['intelligence','项目认知',Network], ['changes','代码变更',GitCompareArrows],
  ['agents','Agent',Bot], ['memory','记忆',Blocks], ['automation','自动化',Timer],
  ['gateway','模型调度',Orbit], ['resources','本机算力',Cpu], ['extensions','扩展',Puzzle], ['settings','设置',Settings],
] as const;
export type Page=typeof pages[number][0];
type Go=(page:Page)=>void;
export type PickTask=(id:string,runId?:string)=>void;

export function RunLink({taskId,runId,pick}:{taskId:string;runId?:string|null;pick:PickTask}) {
  return <button className="quiet-button" type="button" onClick={()=>pick(taskId,runId??undefined)}>
    {runId?'打开运行日志':'打开关联任务'}<ArrowRight/>
  </button>;
}

// 按处理优先级排列；只给计数入口，任务行由下方“当前任务”承担，避免同一任务出现两次。
const followUp=['awaiting_acceptance','needs_input','blocked','failed','unknown','running','pending'];

export function FollowUp({tasks,filter}:{tasks:Task[];filter:(status:string)=>void}) {
  const groups=followUp.map(status=>[status,tasks.filter(t=>t.status===status).length] as const).filter(([,count])=>count);
  if(!groups.length)return null;
  return <section className="desk-block" aria-label="待跟进">
    <header><BellRing/><h2>待跟进</h2></header>
    <div className="follow-status">{groups.map(([status,count])=><button key={status} onClick={()=>filter(status)}>
      <span className={`badge ${statusTone(status)}`}><i/>{statusLabel(status)}</span><b>{count}</b>
    </button>)}</div>
  </section>;
}

export function scrollToTask(logOpen:boolean) {
  document.querySelector(logOpen?'.log-anchor':'.task-walk')?.scrollIntoView({block:'start'});
}

export function TaskContext({task,page,go,targets,clear,logOpen}:{task:Task;page:Page;go:Go;targets:()=>void;clear:()=>void;logOpen:boolean}) {
  return <div className="task-context" role="group" aria-label="当前任务上下文">
    <button className="focus-task" title={task.goal} onClick={()=>{
      if(page==='tasks')scrollToTask(logOpen);
      else go('tasks');
    }}><ListTodo/><strong>{logOpen?'日志：':''}{task.goal}</strong>
      <span className={`badge ${statusTone(task.status)}`}><i/>{statusLabel(task.status)}</span></button>
    <button onClick={()=>go('runs')} aria-pressed={page==='runs'}><History/>任务运行</button>
    <button onClick={targets}><Orbit/>选目标</button>
    <button onClick={()=>go('resources')} aria-pressed={page==='resources'}><Cpu/>全机算力</button>
    <button aria-label="清除当前任务" title="清除当前任务，返回工作空间范围" onClick={clear}><X/></button>
  </div>;
}

export function Mark() {
  return <svg viewBox="0 0 48 48" width="46" height="46" fill="none" aria-hidden="true">
    <path d="M5 14 24 3l19 11v11L24 36 5 25Z" stroke="currentColor" strokeWidth="4" strokeLinejoin="round"/>
    <path d="m5 14 19 11 19-11M24 25v19M5 35l19 10 19-10" stroke="currentColor" strokeWidth="4" strokeLinejoin="round"/>
    <path d="M15 14 24 9l9 5-9 5Z" fill="currentColor"/>
  </svg>;
}

type FinderProps = {workspaces:Workspace[]; select:(id:string)=>void} & (
  | {directoryOnly:true; current?:Workspace}
  | {directoryOnly?:false; tasks:Task[]; go:Go; pick:PickTask; dark:boolean; toggle:()=>void}
);

export function Finder(props:FinderProps) {
  const {workspaces,select,directoryOnly}=props;
  const input=useRef<HTMLInputElement>(null);
  const [limit,setLimit]=useState(30);
  const [open,setOpen]=useState(false);
  const [term,setTerm]=useState('');
  useEffect(()=>{
    if(directoryOnly)return;
    function key(e:KeyboardEvent){
      if((e.metaKey||e.ctrlKey)&&e.key.toLowerCase()==='k'&&!document.querySelector('[role="dialog"]')){
        e.preventDefault();setOpen(true);
      }
    }
    window.addEventListener('keydown',key);
    return ()=>window.removeEventListener('keydown',key);
  },[directoryOnly]);
  const needle=term.trim().toLowerCase();
  const match=(text:string)=>text.toLowerCase().includes(needle);
  const directories=!open?[]:needle?workspaces.filter(w=>match(w.root)):workspaces;
  const actions:{label:string; hint?:string; Icon:typeof Folder; current?:boolean; act:()=>void}[]=[];
  if(open&&!directoryOnly){
    const {go,dark,toggle,tasks,pick}=props;
    for(const [key,label,Icon] of pages){
      const aliases=key==='gateway'?'模型池 网关 服务连接 执行目标 orchestra':key==='resources'?'machinepilot':'';
      if(match(`${label} ${key} ${aliases}`))actions.push({label,Icon,act:()=>go(key)});
    }
    const label=dark?'切换浅色主题':'切换深色主题';
    if(match(label))actions.push({label,Icon:dark?Sun:Moon,act:toggle});
    const end=actions.length+8;
    // 最新任务优先；状态名和验收条件也可检索，例如输入“等待”找出待验收任务。
    for(const t of [...tasks].sort((a,b)=>b.created_at-a.created_at)){
      if(actions.length>=end)break;
      if(!needle||match(`${t.goal} ${t.id} ${statusLabel(t.status)} ${(t.acceptance??[]).join(' ')}`))
        actions.push({label:t.goal,hint:statusLabel(t.status),Icon:ListTodo,act:()=>pick(t.id)});
    }
  }
  for(const w of directories.slice(0,limit))actions.push({label:w.root,Icon:Folder,current:directoryOnly&&props.current?.id===w.id,act:()=>select(w.id)});
  const change=(value:boolean)=>{setOpen(value);setTerm('');setLimit(30);};
  const run=(action:()=>void)=>{change(false);action();};
  const title=directoryOnly?'选择工作空间':'快速切换';
  return <Dialog.Root open={open} onOpenChange={change}>
    {directoryOnly?<Dialog.Trigger className="space-picker" aria-label={title} title={props.current?.root}>
      <Folder/><span>{props.current?.root.split('/').pop()||title}</span><ChevronDown/>
    </Dialog.Trigger>:<Dialog.Trigger className="finder-trigger" aria-label={title}><Search/><span>搜索与切换</span><kbd>Ctrl K</kbd></Dialog.Trigger>}
    <Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content finder" onOpenAutoFocus={event=>{
      event.preventDefault();
      input.current?.focus();
    }} onKeyDown={event=>{
      if(event.nativeEvent.isComposing||!['ArrowUp','ArrowDown'].includes(event.key))return;
      const items=Array.from(event.currentTarget.querySelectorAll<HTMLElement>('input,.finder-list button'));
      const index=items.indexOf(document.activeElement as HTMLElement);
      event.preventDefault();items[(index+(event.key==='ArrowUp'?-1:1)+items.length)%items.length].focus();
    }}>
      <Dialog.Title>{title}</Dialog.Title><Dialog.Close className="icon-button dialog-close" aria-label="关闭"><X/></Dialog.Close>
      <Dialog.Description>{directoryOnly?`按完整路径搜索 ${workspaces.length} 个目录。`:'搜索页面、当前空间的任务或目录路径。'}用方向键选择，回车打开。</Dialog.Description>
      <input ref={input} type="search" aria-label={directoryOnly?'查找工作空间':'查找页面、任务或工作空间'} value={term} onChange={e=>{setTerm(e.target.value);setLimit(30);}} onKeyDown={e=>{
        if(e.key==='Enter'&&!e.nativeEvent.isComposing&&actions.length)run(actions[0].act);
      }}/>
      <div className="finder-list" key={term}>{actions.map(({Icon,label,hint,current,act},i)=><button key={i} aria-current={current||undefined} onClick={()=>run(act)}><Icon/>{label}{hint&&<small>{hint}</small>}</button>)}
        {directories.length>limit&&<button className="quiet-button" onClick={()=>setLimit(limit+30)}>更多目录（还有 {directories.length-limit} 个）</button>}
        {!actions.length&&<p>没有匹配结果，请换个关键词。</p>}</div>
    </Dialog.Content></Dialog.Portal>
  </Dialog.Root>;
}

export function Banner({workspace,go,children}:{workspace?:Workspace;go:Go;children:React.ReactNode}) {
  return <section className="desk-banner">
    <svg aria-hidden="true" viewBox="0 0 520 220" preserveAspectRatio="xMidYMid slice" fill="none">
      {Array.from({length:31},(_,i)=><path key={i} stroke={i%5===0?'#e1fbff':'#87e7f7'} strokeOpacity={i%5===0?.9:.55} strokeWidth={i%5===0?1.7:1}
        d={`M-15 ${185+i*3} C120 ${210-i*7} 125 ${-72+i*6} 266 ${70+i*4} S420 ${225-i*7} 545 ${-45+i*4}`}/>)}
      {Array.from({length:21},(_,i)=><path key={i} stroke="#d1c6ff" strokeOpacity=".64" d={`M80 240 Q${180+i*4} ${180-i*7} 310 ${148-i*4}T550 ${70+i*5}`}/>)}
    </svg>
    <div><h1>{workspace?.root.split('/').pop()||'PraxisMesh 工作台'}</h1>
      <p>{workspace?.root??'接入本机目录，开始第一个任务。'}</p>
      <div className="banner-tools">{workspace&&<><button onClick={()=>go('intelligence')}><Network/>查看项目</button><button onClick={()=>go('changes')}><GitCompareArrows/>查看变更</button></>}{children}</div>
    </div>
  </section>;
}

type Recent={id:string;task_id:string;runtime:string;created_at:number;status:string};
function RunRow({row,goal,pick}:{row:Recent;goal:string;pick:PickTask}) {
  return <button className="desk-row" onClick={()=>pick(row.task_id,row.id)}>
    <CircuitBoard/><span><strong>{goal}</strong><small>{runtimeLabel(row.runtime)}　{formatTime(row.created_at)}</small></span>
    <span className={`badge ${statusTone(row.status)}`}><i/>{statusLabel(row.status)}</span><ChevronRight/>
  </button>;
}

export function TaskRuns({task,runs,error,retry,pick,all}:{task:Task;runs?:Run[];error:unknown;retry:()=>void;pick:PickTask;all:()=>void}) {
  return <section className="desk-block" aria-label="当前任务的运行">
    <header><History/><h2>当前任务的运行</h2><button className="quiet-button" onClick={all}>查看整个工作空间 <ArrowRight/></button></header>
    <p>{task.goal}</p>
    {error?<p role="alert">运行记录不可用。<button className="quiet-button" onClick={retry}>重试</button></p>:
      !runs?<p>正在读取运行记录…</p>:!runs.length?<p>此任务还没有运行记录。</p>:
      runs.slice().reverse().map(row=><RunRow key={row.id} row={row} goal={row.id} pick={pick}/>)}
  </section>;
}

export function RecentRuns({id,tasks,pick,go}:{id:string;tasks:Task[];pick:PickTask;go?:Go}) {
  const runs=useQuery({queryKey:['recent-runs',id],queryFn:()=>request<{runs:Recent[]}>(`/workspaces/${encodeURIComponent(id)}/runs`)});
  const rows=runs.data?.runs;
  return <section className="desk-block" aria-label="最近运行">
    <header><History/><h2>{go?'最近运行':'最近 20 次运行'}</h2>{go&&<button className="quiet-button" onClick={()=>go('runs')}>查看记录 <ArrowRight/></button>}</header>
    {runs.isPending?<p>正在读取运行记录…</p>:runs.isError||!rows?<p>记录不可用。<button className="quiet-button" onClick={()=>void runs.refetch()}>重试</button></p>:
      !rows.length?<p className="muted">此空间还没有运行记录。选择任务并开始执行后，可在这里查看日志。</p>:
      rows.slice(0,go?4:20).map(row=><RunRow key={row.id} row={row} goal={tasks.find(t=>t.id===row.task_id)?.goal??row.task_id} pick={pick}/>)}
  </section>;
}

export function ModelPanel({go,revision,detail=false,onPick}:{go:Go;revision:number;detail?:boolean;onPick?:(target:string)=>void}) {
  const gateway=useGateway();
  const snapshot=gateway.isSuccess?gateway.data:undefined;
  const catalog=useExecutionTargets(revision,detail);
  return <section className="desk-block model-panel" aria-label={detail?'执行目标':'模型调度'}>
    <header><Orbit/><h2>{detail?'执行目标':'模型调度'}</h2>{!detail&&<button className="quiet-button" onClick={()=>go('gateway')}>模型池 <ArrowRight/></button>}</header>
    {!detail&&<>
      <p className="desk-note">{snapshot?.status==='online'?<CheckCheck/>:<Orbit/>}网关{snapshot?statusText[snapshot.status]:gateway.isPending?'读取中…':'状态未知'}</p>
      {snapshot?.models.status==='ok'&&snapshot.models.pools.map(pool=><button className="desk-row" key={pool.id} onClick={()=>go('gateway')}>
        <span><strong>{poolLabel(pool.id)}</strong><small>{pool.targets[0]?`首选：${pool.targets[0].model}`:'暂无成员'}</small></span><b>{pool.targets.length} 个</b><ChevronRight/>
      </button>)}
    </>}
    {detail&&<><p className="muted">执行目录只检查本机前提，不代表已认证或有额度。{onPick?'可将目标带回所选任务，不会自动执行。':'在任务页选中任务后，可在这里指定执行目标。'}</p>
      {catalog.isPending?<p>正在读取执行目标…</p>:catalog.isError?<p role="alert">{serviceHint(catalog.error.message)} <button className="quiet-button" onClick={()=>void catalog.refetch()}>重试目录</button></p>:
        catalog.data.targets.length?catalog.data.targets.map(t=><div className="desk-row" key={t.id}>
          <Bot/><span><strong>{t.model}</strong><small>{t.id}　{t.channel}</small></span>
          {t.task_supported&&t.available?(onPick?<button className="secondary-button" onClick={()=>onPick(t.id)}>用于当前任务</button>:<span>本机前提满足</span>):<span>{serviceHint(t.reason||'不可用于任务')}</span>}
        </div>):<p>执行目录为空。</p>}
    </>}
  </section>;
}

export function Overview({workspace,tasks,pick,go,filter,revision,children}:{workspace?:Workspace;tasks:Task[];pick:PickTask;go:Go;filter:(status:string)=>void;revision:number;children:React.ReactNode}) {
  return <div className="desk-grid"><div>
    {workspace&&<FollowUp tasks={tasks} filter={filter}/>}
    {workspace&&<section className="desk-block"><header><ListTodo/><h2>当前任务</h2><button className="quiet-button" onClick={()=>go('tasks')}>查看任务 <ArrowRight/></button></header>{children}</section>}
    {workspace?<RecentRuns id={workspace.id} tasks={tasks} pick={pick} go={go}/>:<section className="desk-block"><h2>从一个工作空间开始</h2><p>接入现有目录即可创建任务。不会移动源文件或调用模型。</p></section>}
  </div><div><Resources open={()=>go('resources')}/><ModelPanel go={go} revision={revision}/></div></div>;
}

export function Deployment() {
  const report=useQuery({queryKey:['deployment'],queryFn:()=>request<{install_method:string;scenario:string;ok:boolean;problems:{code:string;message:string}[]}>('/system/deployment')});
  return <section className="desk-block"><h2>本机部署</h2>{report.isSuccess?<>
    <p>{report.data.install_method} / {report.data.scenario}：{report.data.ok?'检查通过':'需要检查'}</p>
    {report.data.problems.map(p=><p key={p.code}>{p.message}</p>)}
    <details><summary>完整部署报告与维护命令</summary><pre>{JSON.stringify(report.data,null,2)}</pre></details>
  </>:<p>{report.error?.message??'正在检查部署…'}</p>}</section>;
}
