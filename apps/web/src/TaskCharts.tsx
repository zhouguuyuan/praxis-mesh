import { useEffect, useMemo, useState } from 'react';
import type { Task } from './data';
import { statusLabel, statusTone } from './data';
import './TaskCharts.css';

function stateColor(status: string) {
  if (status === 'running') return 'var(--accent)';
  if (status === 'queued') return 'var(--chart-blue)';
  if (status === 'pending') return 'var(--chart-pending)';
  if (status === 'done') return 'var(--good)';
  switch (statusTone(status)) {
    case 'good': return 'var(--good)';
    case 'waiting': return 'var(--warning)';
    case 'error': return 'var(--error)';
    default: return 'var(--faint)';
  }
}

function localDay(date: Date) {
  return new Date(date.getFullYear(), date.getMonth(), date.getDate()).getTime();
}

function dailyCounts(tasks: Task[], today: number) {
  // Construct each local midnight independently so a DST transition stays one day.
  const days = Array.from({length: 14}, (_, index) => {
    const date = new Date(today);
    date.setDate(date.getDate() + index - 13);
    return {date, count: 0, label: date.toLocaleDateString('en-US', {month:'short', day:'numeric'})};
  });
  const byDate = new Map(days.map(day => [day.date.getTime(), day]));
  for (const task of tasks) {
    const day = byDate.get(localDay(new Date(task.created_at * 1000)));
    if (day) day.count++;
  }
  return days;
}

type Props = { tasks: Task[]; status: string; setStatus: (status: string) => void };

export function TaskCharts({ tasks, status, setStatus }: Props) {
  const [today, setToday] = useState(() => localDay(new Date()));
  useEffect(() => {
    const next = new Date(today);
    next.setDate(next.getDate() + 1);
    const timer = window.setTimeout(() => setToday(localDay(new Date())), Math.max(0, next.getTime() - Date.now()));
    return () => window.clearTimeout(timer);
  }, [today]);
  const days = useMemo(() => dailyCounts(tasks, today), [tasks, today]);
  const peak = Math.max(1, ...days.map(day => day.count));
  const groups = useMemo(() => {
    const counts = new Map<string, number>();
    for (const {status} of tasks) counts.set(status, (counts.get(status) ?? 0) + 1);
    let offset = 0;
    return [...counts].sort(([a], [b]) => statusLabel(a).localeCompare(statusLabel(b), 'en-US'))
      .map(([value, count]) => {
        const start = offset;
        offset += count / tasks.length * 100;
        return {value, count, start, width: offset - start, color: stateColor(value)};
      });
  }, [tasks]);

  return <section className="task-charts" aria-label="Workspace task breakdown">
    <div className="task-chart">
      <h3>All tasks by status</h3>
      <div className="state-chart">
        <div className="state-ring">
          <svg viewBox="0 0 100 100" aria-hidden="true">
            {groups.map(({value, width, start, color}) =>
              <circle key={value} cx="50" cy="50" r="42" pathLength="100" fill="none" stroke={color}
                strokeWidth="11" strokeDasharray={width + ' 100'} strokeDashoffset={-start}
                opacity={status && value !== status ? .24 : 1}/>)}
          </svg>
          <strong>{tasks.length}</strong>
        </div>
        <div className="state-legend">
          {groups.map(({value, count, color}) => <button key={value} type="button" aria-pressed={status === value}
            aria-label={'Filter tasks by ' + statusLabel(value) + ' (' + count + ')'}
            onClick={() => setStatus(status === value ? '' : value)}>
            <i style={{background:color}}/><span>{statusLabel(value)}</span><b>{count}</b>
          </button>)}
        </div>
      </div>
    </div>
    <div className="task-chart">
      <h3>Tasks created <span>Last 14 days</span></h3>
      <ol className="task-histogram">
        {days.map(({date, label, count}) =>
          <li key={date.getTime()} title={label + ' · ' + count} aria-label={label + ', ' + count + ' tasks'}>
            <span aria-hidden="true">{count || ''}</span>
            <i data-count={count} style={{height: (count / peak * 72) + '%'}}/>
          </li>)}
      </ol>
      <div className="histogram-axis"><span>{days[0].label}</span><span>Today</span></div>
    </div>
  </section>;
}
