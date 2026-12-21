import { useEffect, useMemo, useState } from 'react';
import type { Task } from './data';
import { statusLabel } from './data';

function localDay(date:Date) {
  return new Date(date.getFullYear(),date.getMonth(),date.getDate()).getTime();
}

// 按本地日历移动，夏令时的切换日不一定有 24 小时。
function dailyCounts(tasks:Task[],today:number) {
  const days=Array.from({length:14},(_,index)=>{
    const date=new Date(today);
    date.setDate(date.getDate()+index-13);
    return {date:date.getTime(),count:0,label:date.toLocaleDateString('zh-CN',{month:'short',day:'numeric'})};
  });
  const byDate=new Map(days.map(day=>[day.date,day]));
  for(const task of tasks){
    const day=byDate.get(localDay(new Date(task.created_at*1000)));
    if(day)day.count++;
  }
  return days;
}

export function TaskCharts({tasks,status,setStatus}:{tasks:Task[];status:string;setStatus:(value:string)=>void}) {
  const [today,setToday]=useState(()=>localDay(new Date()));
  useEffect(()=>{
    const next=new Date(today);
    next.setDate(next.getDate()+1);
    const timer=window.setTimeout(()=>setToday(localDay(new Date())),Math.max(0,next.getTime()-Date.now()));
    return ()=>window.clearTimeout(timer);
  },[today]);
  const days=useMemo(()=>dailyCounts(tasks,today),[tasks,today]);
  const peak=Math.max(1,...days.map(day=>day.count));
  const counts=new Map<string,number>();
  for(const task of tasks)counts.set(task.status,(counts.get(task.status)??0)+1);
  return <section className="task-stats" aria-label="工作空间任务统计">
    <div><h3>全部任务按状态筛选</h3><div className="status-options">
      {Array.from(counts,([key,n])=><button type="button" key={key} aria-pressed={status===key} onClick={()=>setStatus(status===key?'':key)}>{statusLabel(key)} <b>{n}</b></button>)}
    </div></div>
    <div><h3>近 14 天新建任务</h3><div className="day-bars">
      {days.map(day=><span tabIndex={0} key={day.date} aria-label={`${day.label}新建 ${day.count} 项`}>
        <i style={{height:`${100*day.count/peak}%`}}/><span role="tooltip">{day.label}：{day.count} 项</span>
      </span>)}
    </div><div className="day-axis"><span>{days[0].label}</span><span>今天</span></div>
    <details><summary>每日明细</summary><table><thead><tr><th>日期</th><th>新建任务</th></tr></thead>
      <tbody>{days.map(day=><tr key={day.date}><th>{day.label}</th><td>{day.count}</td></tr>)}</tbody></table></details></div>
  </section>;
}
