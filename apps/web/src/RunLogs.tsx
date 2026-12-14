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
        // Consecutive chunks share a decoder so UTF-8 characters that straddle a byte boundary are not corrupted.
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
      <button className="secondary-button" disabled={pending} onClick={restart}>Read again from the start</button>
      <button className="secondary-button" disabled={pending||!chunk?.available||chunk.eof||!!error} onClick={()=>setPosition(current=>({offset:chunk!.next_offset,revision:current.revision+1}))}>Read next log chunk</button>
    </div>
    {pending&&<p className="hint" role="status">Reading logs…</p>}
    {error&&<div role="alert" className="error-box">{error}<button className="quiet-button" disabled={pending} onClick={()=>setPosition(current=>({...current,revision:current.revision+1}))}>Retry reading</button></div>}
    {chunk&&<>
      <p className="hint">Bytes {chunk.offset}–{chunk.next_offset} · {chunk.eof?'End of log reached; this does not prove task acceptance':'Not at the end yet; read subsequent logs manually'}</p>
      {!chunk.available?<p role="status">This Run has no readable {stream} log yet; the process may not have started or this stream was not provided.</p>
        :<pre className="run-log-output" aria-label={`${stream} raw log`}>{chunk.text||(chunk.eof?' (no output in this chunk)':' (no new output)')}</pre>}
    </>}
  </div>;
}

export function RunLogs({taskId,runId,onClose}:{taskId:string;runId:string;onClose:()=>void}) {
  const [stream,setStream]=useState('stdout');
  return <section className="run-logs" aria-label="Raw Run logs">
    <div className="section-toolbar"><h3>Raw execution logs</h3><button className="quiet-button" onClick={onClose}>Close logs</button></div>
    <p className="hint">Reads only output already saved for the current Run; does not start processes or send input. At most 32 KiB per read; later chunks replace the current view. Log text is not a success receipt or acceptance evidence. PTY stderr is merged into stdout.</p>
    <label>Log stream<select aria-label="Log stream" value={stream} onChange={event=>setStream(event.target.value)}><option value="stdout">stdout · standard output</option><option value="stderr">stderr · standard error</option></select></label>
    <LogStream key={`${taskId}/${runId}/${stream}`} taskId={taskId} runId={runId} stream={stream}/>
  </section>;
}
