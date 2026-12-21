import { useMemo, useRef, useState } from 'react';
import { AlertTriangle, Layers, ListTodo } from 'lucide-react';
import type { Task } from './data';
import { formatTime, statusLabel, statusTone } from './data';
import { TaskCharts } from './TaskCharts';
import './TaskList.css';

const PAGE_SIZE = 30;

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
  const [page, setPage] = useState(0);
  const summary = useRef<HTMLParagraphElement>(null);
  const [status, updateStatus] = useState('');
  function setStatus(value: string) {
    updateStatus(value);
    setPage(0);
  }
  const [order, setOrder] = useState<'newest' | 'oldest'>('newest');
  const statuses = useMemo(() => {
    const values = new Set(tasks.map(task => task.status));
    if (status) values.add(status);
    return [...values].sort((a, b) => statusLabel(a).localeCompare(statusLabel(b), 'zh-CN'));
  }, [tasks, status]);
  const ordered = useMemo(() => [...tasks].sort((a, b) => order === 'newest'
    ? b.created_at - a.created_at : a.created_at - b.created_at), [tasks, order]);
  const filteredTasks = useMemo(() => {
    const needle = query.trim().toLocaleLowerCase();
    if (!needle && !status) return ordered;
    return ordered.filter(task => (!status || task.status === status) && (!needle ||
      [task.goal, task.id, ...(task.acceptance ?? [])].some(value => value.toLocaleLowerCase().includes(needle))));
  }, [ordered, query, status]);
  const count = filteredTasks.length;
  const pages = Math.ceil(count / PAGE_SIZE);
  // 实时刷新可能移除末页的最后一项。
  const current = Math.max(0, Math.min(page, pages - 1));
  const start = current * PAGE_SIZE;
  const visible = compact ? filteredTasks.slice(0, 5) : filteredTasks.slice(start, start + PAGE_SIZE);
  function turn(next: number) {
    setPage(next);
    summary.current?.focus({preventScroll:true});
    summary.current?.scrollIntoView({block:'start'});
  }
  const pager = !compact && pages > 1 && <div className="task-pager" role="group" aria-label="任务分页">
    <button className="secondary-button" disabled={!current} onClick={() => turn(current - 1)}>上一页</button>
    <span>{current + 1} / {pages}</span>
    <button className="secondary-button" disabled={current + 1 === pages} onClick={() => turn(current + 1)}>下一页</button>
  </div>;
  const hasFilter = !!query.trim() || !!status;

  return <>
    {loading && <p className="muted" role="status">正在读取任务…</p>}
    <Failure error={error}/>
    {!!error && <button className="secondary-button" disabled={loading} onClick={onRetry}>重试读取任务</button>}
    {!compact&&!!tasks.length&&!error&&<TaskCharts tasks={tasks} status={status} setStatus={setStatus}/>}
    {!compact&&!!tasks.length && <div className="task-list-toolbar">
      <label className="task-filter task-filter-search"><span>搜索任务</span><input type="search" aria-label="搜索任务" value={query} onChange={event => {setQuery(event.target.value); setPage(0);}} placeholder="目标、ID或验收条件"/></label>
      <label className="task-filter"><span>任务状态</span><select aria-label="任务状态" value={status} onChange={event => setStatus(event.target.value)}><option value="">全部</option>{statuses.map(value => <option value={value} key={value}>{statusLabel(value)}</option>)}</select></label>
      <label className="task-filter"><span>任务排序</span><select aria-label="任务排序" value={order} onChange={event => {setOrder(event.target.value as 'newest' | 'oldest'); setPage(0);}}><option value="newest">最新优先</option><option value="oldest">最早优先</option></select></label>
    </div>}
    {!compact&&!!tasks.length && <div className="task-range">
      <p ref={summary} className="task-list-summary" tabIndex={-1} aria-live="polite">
        {pages > 1 && `第 ${start + 1}–${start + visible.length} 项 · `}{hasFilter && `匹配 ${count} / `}共 {tasks.length} 项
      </p>{pager}
    </div>}
    {filteredTasks.length ? <div className="task-list">{visible.map(task => <button className={`task-row ${selected === task.id ? 'selected' : ''}`} key={task.id} onClick={() => onSelect(task.id)}><span className="task-glyph"><ListTodo size={23}/></span><span><strong>{task.goal}</strong><small>{compact?formatTime(task.created_at):task.id}</small></span><Badge value={task.status}/>{!compact&&<span className="task-date">{formatTime(task.created_at)}</span>}</button>)}</div>
      : tasks.length && hasFilter ? <div className="task-filter-empty"><p>没有匹配的任务</p><button className="secondary-button" onClick={() => {setQuery(''); setStatus('');}}>清除筛选</button></div>
      : !loading && !error && <Empty title="尚无任务">点击右上角“新任务”，填写目标和验收条件；创建不会立即调用模型。</Empty>}
    {pager}
  </>;
}
