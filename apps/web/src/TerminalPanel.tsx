import { useEffect, useRef, useState } from 'react';
import type { Terminal } from '@xterm/xterm';
import { openTerminal } from './api';

export function TerminalPanel({taskId,runId,onClose}:{taskId:string;runId:string;onClose:()=>void}) {
  const container=useRef<HTMLDivElement>(null);
  const [status,setStatus]=useState('Negotiating terminal capabilities');
  const [error,setError]=useState('');
  useEffect(()=>{
    let disposed=false, ended=false, writable=false, ready=false, inFlight=false;
    let socket:WebSocket|undefined, term:Terminal|undefined, observer:ResizeObserver|undefined;
    const pending:Array<{data:string;encoding:string;size:number}>=[];
    let queuedBytes=0;
    const sendNext=()=>{
      if(!ready||!writable||inFlight||socket?.readyState!==WebSocket.OPEN||!pending.length)return;
      const next=pending.shift()!;queuedBytes-=next.size;inFlight=true;
      socket.send(JSON.stringify({type:'input',data:next.data,encoding:next.encoding}));
    };
    const input=(data:string,binary=false)=>{
      const size=binary?data.length:new TextEncoder().encode(data).length;
      if(!size||!ready||!writable)return;
      if(size>16_384||queuedBytes+size>65_536){setError('Input exceeds the local send-queue budget; this input was not sent and was not truncated or replayed automatically.');return;}
      pending.push({data:binary?btoa(data):data,encoding:binary?'base64':'utf-8',size});queuedBytes+=size;sendNext();
    };
    void Promise.all([import('@xterm/xterm'),import('@xterm/addon-fit')]).then(([core,addons])=>{
      if(disposed||!container.current)return;
      term=new core.Terminal({disableStdin:true,scrollback:1500,fontSize:12,
        fontFamily:'"JetBrains Mono",ui-monospace,monospace',theme:{background:'#141820',foreground:'#d8deeb',cursor:'#9887ef'}});
      const fit=new addons.FitAddon();term.loadAddon(fit);term.open(container.current);fit.fit();
      socket=openTerminal(taskId,runId);
      const resize=()=>{fit.fit();if(ready&&writable&&socket?.readyState===WebSocket.OPEN&&term)socket.send(JSON.stringify({type:'resize',rows:term.rows,cols:term.cols}));};
      observer=new ResizeObserver(resize);observer.observe(container.current);
      term.onData(data=>input(data));term.onBinary(data=>input(data,true));
      socket.onmessage=event=>{
        if(disposed||!term)return;
        try {
          const frame=JSON.parse(event.data);
          if(frame.type==='ready'){
            ready=true;writable=frame.capabilities.send===true;term.options.disableStdin=!writable;
            setStatus(writable?'Native PTY connected; input enabled':'Read-only terminal replay; input disabled');resize();if(writable)term.focus();
          } else if(frame.type==='output'){
            term.write(Uint8Array.from(atob(frame.data),(character:string)=>character.charCodeAt(0)));
          } else if(frame.type==='input_ack'){
            inFlight=false;
            if(frame.complete===true)sendNext();
            else{writable=false;term.options.disableStdin=true;pending.length=0;queuedBytes=0;setError(`Native terminal writes only to ${frame.written}/${frame.requested} bytes; input stopped and is not replayed automatically. Check the native state first.`);}
          } else if(frame.type==='error'){
            writable=false;term.options.disableStdin=true;setError(frame.detail??'Terminal operation failed; no automatic retry');
          } else if(frame.type==='eof'){
            ended=true;writable=false;term.options.disableStdin=true;setStatus('Terminal process ended; this does not prove goal completion');
          }
        } catch {setError('Terminal response violates protocol; connection closed without replaying input');socket?.close();}
      };
      socket.onerror=()=>{if(!disposed)setError('Terminal connection failed; check the local token, Origin and Runtime capabilities');};
      socket.onclose=()=>{ready=false;writable=false;if(term)term.options.disableStdin=true;if(!disposed&&!ended)setStatus('Disconnected; the native Run is not cancelled by this and no automatic reconnect was attempted');};
    }).catch(problem=>{if(!disposed)setError(String(problem));});
    return()=>{disposed=true;observer?.disconnect();socket?.close();term?.dispose();};
  },[taskId,runId]);
  return <section className="interactive-terminal" aria-label="Native Run interactive terminal">
    <div className="section-toolbar"><strong>{status}</strong><button className="quiet-button" onClick={onClose}>Disconnect terminal without cancelling Run</button></div>
    <p className="hint">Connects only to the PTY already started by the current Task / Run, keeping native interaction and approvals; it does not start a system shell, read other sessions or replay input automatically.</p>
    {error&&<p role="alert" className="inline-error">{error}</p>}
    <div className="interactive-terminal-canvas" ref={container} aria-label="Terminal input and raw output"/>
  </section>;
}
