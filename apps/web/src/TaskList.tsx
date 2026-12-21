import { useMemo, useState } from 'react';
import { AlertTriangle, Layers, ListTodo } from 'lucide-react';
import type { Task } from './data';
import { formatTime, statusLabel, statusTone } from './data';
import { TaskCharts } from './TaskCharts';
import './TaskList.css';

type TaskListProps = {
  compact?: boolean;
  tasks: Task[];
  selected: string;
  onSelect: (id: string) => void;
  loading: boolean;
  error: unknown;
  onRetry: () => void;
};

function Badge({value}: {value?: string}) {
  return <span className={`badge ${statusTone(value)}`}><i/>{statusLabel(value)}</span>;
}

function Empty({title, children}: {title: string; children: string}) {
  return <div className="empty"><div className="empty-mark"><Layers size={24}/></div><h2>{title}</h2><p>{children}</p></div>;
}

function Failure({error}: {error: unknown}) {
  return error ? <div className="error-box" role="alert"><AlertTriangle size={16}/><span>{error instanceof Error ? error.message : String(error)}</span></div> : null;
}

export function TaskList({compact, tasks, selected, onSelect, loading, error, onRetry}: TaskListProps) {
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [order, setOrder] = useState<'newest' | 'oldest'>('newest');
  const statuses = useMemo(() => {
    const values = new Set(tasks.map(task => task.status));
    if (status) values.add(status);
    return [...values].sort((a, b) => statusLabel(a).localeCompare(statusLabel(b), 'zh-CN'));
  }, [tasks, status]);
  const filteredTasks = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    return tasks.map((task, index) => ({task, index})).filter(({task}) => {
      const matchesQuery = !needle || [task.goal, task.id, ...(task.acceptance ?? [])]
        .some(value => value.toLocaleLowerCase().includes(needle));
      return matchesQuery && (!status || task.status === status);
    }).sort((a, b) => {
      const difference = order === 'newest'
        ? b.task.created_at - a.task.created_at
        : a.task.created_at - b.task.created_at;
      return difference || a.index - b.index;
    }).map(({task}) => task);
  }, [tasks, query, status, order]);
  const hasFilter = !!query.trim() || !!status;

  return <>
    {loading && <p className="muted" role="status">正在读取任务…</p>}
    <Failure error={error}/>
    {!!error && <button className="secondary-button" disabled={loading} onClick={onRetry}>重试读取任务</button>}
    {!compact&&!!tasks.length&&!error&&<TaskCharts tasks={tasks} status={status} setStatus={setStatus}/>}
    {!compact&&!!tasks.length && <div className="task-list-toolbar">
      <label className="task-filter task-filter-search"><span>搜索任务</span><input type="search" aria-label="搜索任务" value={query} onChange={event => setQuery(event.target.value)} placeholder="目标、ID或验收条件"/></label>
      <label className="task-filter"><span>任务状态</span><select aria-label="任务状态" value={status} onChange={event => setStatus(event.target.value)}><option value="">全部</option>{statuses.map(value => <option value={value} key={value}>{statusLabel(value)}</option>)}</select></label>
      <label className="task-filter"><span>任务排序</span><select aria-label="任务排序" value={order} onChange={event => setOrder(event.target.value as 'newest' | 'oldest')}><option value="newest">最新优先</option><option value="oldest">最早优先</option></select></label>
    </div>}
    {!compact&&!!tasks.length && <p className="task-list-summary">显示 {filteredTasks.length} / 共 {tasks.length} 项</p>}
    {filteredTasks.length ? <div className="task-list">{filteredTasks.slice(0,compact?5:undefined).map(task => <button className={`task-row ${selected === task.id ? 'selected' : ''}`} key={task.id} onClick={() => onSelect(task.id)}><span className="task-glyph"><ListTodo size={23}/></span><span><strong>{task.goal}</strong><small>{compact?formatTime(task.created_at):task.id}</small></span><Badge value={task.status}/>{!compact&&<span className="task-date">{formatTime(task.created_at)}</span>}</button>)}</div>
      : tasks.length && hasFilter ? <div className="task-filter-empty"><p>没有匹配的任务</p><button className="secondary-button" onClick={() => {setQuery(''); setStatus('');}}>清除筛选</button></div>
      : !loading && !error && <Empty title="尚无任务">点击右上角“新任务”，填写目标和验收条件；创建不会立即调用模型。</Empty>}
  </>;
}
