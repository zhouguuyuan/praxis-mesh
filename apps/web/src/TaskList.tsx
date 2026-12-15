import { useMemo, useState } from 'react';
import { AlertTriangle, Layers, ListTodo } from 'lucide-react';
import type { Task } from './data';
import { formatTime, statusLabel, statusTone } from './data';
import { TaskCharts } from './TaskCharts';
import './TaskList.css';

type TaskListProps = {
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

export function TaskList({tasks, selected, onSelect, loading, error, onRetry}: TaskListProps) {
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [order, setOrder] = useState<'newest' | 'oldest'>('newest');
  const statuses = useMemo(() => {
    const values = new Set(tasks.map(task => task.status));
    if (status) values.add(status);
    return [...values].sort((a, b) => statusLabel(a).localeCompare(statusLabel(b), 'en-US'));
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
    {loading && <p className="muted" role="status">Reading tasks…</p>}
    <Failure error={error}/>
    {!!error && <button className="secondary-button" disabled={loading} onClick={onRetry}>Retry reading tasks</button>}
    {tasks.length > 0 && !error && <TaskCharts tasks={tasks} status={status} setStatus={setStatus}/>}
    {!!tasks.length && <div className="task-list-toolbar">
      <label className="task-filter task-filter-search"><span>Search tasks</span><input type="search" aria-label="Search tasks" value={query} onChange={event => setQuery(event.target.value)} placeholder="Goal, ID or acceptance criteria"/></label>
      <label className="task-filter"><span>Task status</span><select aria-label="Task status" value={status} onChange={event => setStatus(event.target.value)}><option value="">All</option>{statuses.map(value => <option value={value} key={value}>{statusLabel(value)}</option>)}</select></label>
      <label className="task-filter"><span>Task order</span><select aria-label="Task order" value={order} onChange={event => setOrder(event.target.value as 'newest' | 'oldest')}><option value="newest">Newest first</option><option value="oldest">Oldest first</option></select></label>
    </div>}
    {!!tasks.length && <p className="task-list-summary">Showing {filteredTasks.length} / Total {tasks.length} items</p>}
    {filteredTasks.length ? <div className="task-list">{filteredTasks.map(task => <button className={`task-row ${selected === task.id ? 'selected' : ''}`} key={task.id} onClick={() => onSelect(task.id)}><span className="task-glyph"><ListTodo size={17}/></span><span><strong>{task.goal}</strong><small>{task.id}</small></span><Badge value={task.status}/><span className="task-date">{formatTime(task.created_at)}</span></button>)}</div>
      : tasks.length && hasFilter ? <div className="task-filter-empty"><p>No matching tasks</p><button className="secondary-button" onClick={() => {setQuery(''); setStatus('');}}>Clear filters</button></div>
      : !loading && !error && <Empty title="No tasks yet">Click “New task” at the top right and fill in the goal and acceptance criteria; creating it does not call a model immediately.</Empty>}
  </>;
}
