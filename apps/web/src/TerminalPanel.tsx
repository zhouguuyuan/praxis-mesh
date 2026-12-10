import { useEffect, useRef, useState } from 'react';
import type { Terminal } from '@xterm/xterm';
import { openTerminal } from './api';

export function TerminalPanel({taskId,runId,onClose}:{taskId:string;runId:string;onClose:()=>void}) {
  const container=useRef<HTMLDivElement>(null);
  const [status,setStatus]=useState('正在协商终端能力');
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
      if(size>16_384||queuedBytes+size>65_536){setError('输入超过本机发送队列预算；本次输入未发送，没有自动截断或重放。');return;}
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
            setStatus(writable?'原生 PTY 已连接，可输入':'终端只读回放，不接受输入');resize();if(writable)term.focus();
          } else if(frame.type==='output'){
            term.write(Uint8Array.from(atob(frame.data),(character:string)=>character.charCodeAt(0)));
          } else if(frame.type==='input_ack'){
            inFlight=false;
            if(frame.complete===true)sendNext();
            else{writable=false;term.options.disableStdin=true;pending.length=0;queuedBytes=0;setError(`原生终端只写入 ${frame.written}/${frame.requested} 字节，已停止输入，不自动重放；请先核对原生状态。`);}
          } else if(frame.type==='error'){
            writable=false;term.options.disableStdin=true;setError(frame.detail??'终端操作失败；未自动重试');
          } else if(frame.type==='eof'){
            ended=true;writable=false;term.options.disableStdin=true;setStatus('终端进程已结束；不代表任务目标完成');
          }
        } catch {setError('终端响应不符合协议；连接已关闭，未重放输入');socket?.close();}
      };
      socket.onerror=()=>{if(!disposed)setError('终端连接失败；检查本机令牌、Origin 和 Runtime 能力');};
      socket.onclose=()=>{ready=false;writable=false;if(term)term.options.disableStdin=true;if(!disposed&&!ended)setStatus('连接已断开；原生 Run 不会因此取消，未自动重连');};
    }).catch(problem=>{if(!disposed)setError(String(problem));});
    return()=>{disposed=true;observer?.disconnect();socket?.close();term?.dispose();};
  },[taskId,runId]);
  return <section className="interactive-terminal" aria-label="原生 Run 交互终端">
    <div className="section-toolbar"><strong>{status}</strong><button className="quiet-button" onClick={onClose}>断开终端，不取消 Run</button></div>
    <p className="hint">只连接当前 Task／Run 已启动的 PTY，保留原生交互和审批；不会启动系统 Shell、读取其他会话或自动重放输入。</p>
    {error&&<p role="alert" className="inline-error">{error}</p>}
    <div className="interactive-terminal-canvas" ref={container} aria-label="终端输入和原始输出"/>
  </section>;
}
