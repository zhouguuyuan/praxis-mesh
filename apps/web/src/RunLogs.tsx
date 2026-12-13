import { useEffect, useRef, useState } from 'react';
import { request } from './api';

type LogChunk = {
  run_id:string; stream:string; available:boolean; data:string; encoding:'base64';
  offset:number; next_offset:number; eof:boolean;
};

function LogStream({taskId,runId,stream}:{taskId:string;runId:string;stream:string}) {
  const [position,setPosition]=useState({offset:0,revision:0});
  const [chunk,setChunk]=useState<(LogChunk&{text:string})>();
  const [pending,setPending]=useState(true);
  const [error,setError]=useState('');
  const decoder=useRef(new TextDecoder());
  useEffect(()=>{
    const controller=new AbortController();
    setPending(true);setError('');
    void request<LogChunk>(`/tasks/${encodeURIComponent(taskId)}/runs/${encodeURIComponent(runId)}/logs?stream=${stream}&offset=${position.offset}&limit=32768`,{signal:controller.signal})
      .then(result=>{
        if(controller.signal.aborted)return;
        const bytes=Uint8Array.from(atob(result.data),character=>character.charCodeAt(0));
        // 连续分块共享解码器，避免 UTF-8 字符恰好跨越字节边界时被破坏。
        const text=decoder.current.decode(bytes,{stream:!result.eof});
        setChunk({...result,text});
      }).catch(problem=>{if(!controller.signal.aborted)setError(problem instanceof Error?problem.message:String(problem));})
      .finally(()=>{if(!controller.signal.aborted)setPending(false);});
    return()=>controller.abort();
  },[taskId,runId,stream,position]);
  function restart() {
    decoder.current=new TextDecoder();setChunk(undefined);
    setPosition(current=>({offset:0,revision:current.revision+1}));
  }
  return <div aria-busy={pending}>
    <div className="section-toolbar">
      <button className="secondary-button" disabled={pending} onClick={restart}>从头重新读取</button>
      <button className="secondary-button" disabled={pending||!chunk?.available||chunk.eof||!!error} onClick={()=>setPosition(current=>({offset:chunk!.next_offset,revision:current.revision+1}))}>读取后续日志</button>
    </div>
    {pending&&<p className="hint" role="status">正在读取日志…</p>}
    {error&&<div role="alert" className="error-box">{error}<button className="quiet-button" disabled={pending} onClick={()=>setPosition(current=>({...current,revision:current.revision+1}))}>重试读取</button></div>}
    {chunk&&<>
      <p className="hint">字节 {chunk.offset}–{chunk.next_offset} · {chunk.eof?'已到日志末尾，不代表任务验收通过':'尚未结束；可手动读取后续日志'}</p>
      {!chunk.available?<p role="status">此 Run 尚无可读取的 {stream} 日志；可能未启动进程，或未提供此输出流。</p>
        :<pre className="run-log-output" aria-label={`${stream} 原始日志`}>{chunk.text||(chunk.eof?'（此段没有输出）':'（当前没有新输出）')}</pre>}
    </>}
  </div>;
}

export function RunLogs({taskId,runId,onClose}:{taskId:string;runId:string;onClose:()=>void}) {
  const [stream,setStream]=useState('stdout');
  return <section className="run-logs" aria-label="Run 原始日志">
    <div className="section-toolbar"><h3>原始执行日志</h3><button className="quiet-button" onClick={onClose}>关闭日志</button></div>
    <p className="hint">只读取当前 Run 已保存的输出，不启动进程、不发送输入。每次最多 32 KiB，后续分块替换当前显示；日志文本不是成功收据或验收证据。PTY 的 stderr 已合入 stdout。</p>
    <label>日志输出流<select aria-label="日志输出流" value={stream} onChange={event=>setStream(event.target.value)}><option value="stdout">stdout · 标准输出</option><option value="stderr">stderr · 标准错误</option></select></label>
    <LogStream key={`${taskId}/${runId}/${stream}`} taskId={taskId} runId={runId} stream={stream}/>
  </section>;
}
