import { useEffect, useRef, useState } from 'react';
import type { Terminal } from '@xterm/xterm';
import type { ActivityEvent } from './data';
import { eventLabel, eventText, formatTime } from './data';

export function Activity({events, connected, error}: {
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
        catch {setTerminalError('Unable to decode raw terminal bytes; no replacement text was used to fabricate output');}
      } else terminal.current.write(`[${formatTime(event.created_at)}] ${event.kind}\r\n${eventText(event)}\r\n`);
    }
  }, [events, output, ready]);
  return <section className={`activity ${expanded?'':'activity-collapsed'}`} aria-label="Actual run activity">
    <div className="section-toolbar"><div className="tabs">
      <button className={!output ? 'selected' : ''} onClick={() => {setOutput(false);setExpanded(true);}}>Live activity</button>
      <button className={output ? 'selected' : ''} onClick={() => {setOutput(true);setExpanded(true);}}>Run output</button>
    </div><button className="quiet-button activity-toggle" aria-expanded={expanded} onClick={()=>setExpanded(!expanded)}>{expanded?'Collapse activity':`Expand activity (${events.length})`}</button><span className="stream-state"><i className={connected ? 'indicator good' : 'indicator'}/>{connected ? 'Event stream connected' : 'Event stream disconnected'}</span></div>
    {(error || terminalError) && <p className="inline-error">{error || terminalError}</p>}
    {expanded&&(output ? <div className="terminal" ref={container} aria-label="Read-only run output; not an interactive shell"/>
      : <div className="event-list">{events.length ? [...events].reverse().map(event => <div className="event-row" key={event.seq}>
        <time>{formatTime(event.created_at)}</time><span className="event-kind">{eventLabel(event.kind)}</span><div>{eventText(event)}<details className="event-detail"><summary>Raw record</summary><code>{event.kind}</code><pre>{JSON.stringify(event.payload,null,2)}</pre></details></div>
      </div>) : <p className="empty-inline">No public activity for this workspace yet. Select a task to see its private run events.</p>}</div>)}
  </section>;
}
