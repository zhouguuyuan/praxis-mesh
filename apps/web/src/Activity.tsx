import { useEffect, useRef, useState } from 'react';
import type { PickTask } from './Desk';
import { RunLink } from './Desk';
import type { Terminal } from '@xterm/xterm';
import type { ActivityEvent } from './data';
import { eventLabel, eventText, formatTime } from './data';

export function Activity({events, connected, error, pick}: {
  pick:PickTask;
  events: ActivityEvent[]; connected: boolean; error?: string;
}) {
  const [output, setOutput] = useState(false);
  const [expanded,setExpanded]=useState(false);
  const container = useRef<HTMLDivElement>(null);
  const terminal = useRef<Terminal | null>(null);
  const [ready,setReady] = useState(0);
  const [terminalError,setTerminalError] = useState('');
  useEffect(() => {
    if (!expanded || !output || !container.current) return;
    let disposed = false;
    let resize: ResizeObserver | undefined;
    let created: Terminal | undefined;
    void Promise.all([import('@xterm/xterm'),import('@xterm/addon-fit')]).then(([core,addons])=>{
      if (disposed || !container.current) return;
      const term = new core.Terminal({disableStdin: true, scrollback: 1000, convertEol: false,
        fontSize: 12, fontFamily: '"JetBrains Mono", ui-monospace, monospace',
        theme: {background: '#141820', foreground: '#d8deeb', cursor: '#9887ef'}});
      const fit = new addons.FitAddon();
      term.loadAddon(fit);term.open(container.current);
      terminal.current=term;created=term;
      resize=new ResizeObserver(()=>fit.fit());resize.observe(container.current);fit.fit();
      setReady(value=>value+1);setTerminalError('');
    }).catch(error=>{if(!disposed)setTerminalError(String(error));});
    return ()=>{disposed=true;resize?.disconnect();created?.dispose();terminal.current=null;};
  }, [output,expanded]);
  useEffect(() => {
    if (!output || !terminal.current) return;
    terminal.current.reset();
    for (const event of events) {
      if(event.kind==='terminal.output'&&event.payload?.encoding==='base64'&&typeof event.payload.data==='string'){
        try {terminal.current.write(Uint8Array.from(atob(event.payload.data),character=>character.charCodeAt(0)));}
        catch {setTerminalError('终端原始字节无法解码；没有用替代文本伪造输出');}
      } else terminal.current.write(`[${formatTime(event.created_at)}] ${event.kind}\r\n${eventText(event)}\r\n`);
    }
  }, [events, output, ready]);
  return <section className={`activity ${expanded?'':'activity-collapsed'}`} aria-label="真实运行活动">
    <div className="section-toolbar"><div className="tabs">
      <button className={!output ? 'selected' : ''} onClick={() => {setOutput(false);setExpanded(true);}}>实时活动</button>
      <button className={output ? 'selected' : ''} onClick={() => {setOutput(true);setExpanded(true);}}>运行输出</button>
    </div><button className="quiet-button activity-toggle" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>{expanded?'收起活动':`展开活动（${events.length}）`}</button><span className="stream-state"><i className={connected ? 'indicator good' : 'indicator'}/>{connected ? '事件流已连接' : '事件流未连接'}</span></div>
    {(error || terminalError) && <p className="inline-error">{error || terminalError}</p>}
    {expanded&&(output ? <div className="terminal" ref={container} aria-label="只读运行输出；不是交互式Shell"/>
      : <div className="event-list">{events.length ? [...events].reverse().map(event => <div className="event-row" key={event.seq}>
        <time>{formatTime(event.created_at)}</time><span className="event-kind">{eventLabel(event.kind)}</span><div>{eventText(event)}
          {event.task_id&&event.run_id&&<RunLink taskId={event.task_id} runId={event.run_id} pick={pick}/>}
          <EventDetail event={event}/></div>
      </div>) : <p className="empty-inline">还没有此工作空间的公共活动。选择任务可查看该任务的私有运行事件。</p>}</div>)}
  </section>;
}

// 活动流最多保留 500 条；原始记录展开时才序列化，避免每次刷新都处理全部载荷。
function EventDetail({event}:{event:ActivityEvent}) {
  const [open,setOpen]=useState(false);
  return <details className="event-detail" onToggle={e=>setOpen(e.currentTarget.open)}><summary>原始记录</summary>
    {open&&<><code>{event.kind}</code><pre>{JSON.stringify(event.payload,null,2)}</pre></>}</details>;
}
