import {useState} from 'react';
import {useQuery} from '@tanstack/react-query';
import {request} from './api';
import './Changes.css';

type ChangedFile={path:string;index_status:string;worktree_status:string;previous_path?:string};
type ChangeList={status:'available'|'not_repository'|'unavailable';files:ChangedFile[];truncated:boolean;untracked:'not_enumerated';reason?:string};
type FileDiff={status:'available'|'binary';path:string;text:string;truncated:boolean;reason?:string};
const statuses:Record<string,string>={M:'Modified',A:'Added',D:'Deleted',R:'Renamed',C:'Copied',U:'Conflict','?':'Untracked','!':'Ignored',' ':'Unchanged'};
const status=(code:string)=>statuses[code]??`Unrecognized status ${code}`;
function Failure({error}:{error:unknown}){return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>:null;}

export function Changes({workspaceId}:{workspaceId:string}){
  const [selected,setSelected]=useState('');
  const base=`/workspaces/${encodeURIComponent(workspaceId)}/changes`;
  const changes=useQuery({queryKey:['changes',workspaceId],queryFn:()=>request<ChangeList>(base),retry:false});
  const file=changes.data?.files.find(item=>item.path===selected);
  const diff=useQuery({queryKey:['file-diff',workspaceId,selected],queryFn:()=>request<FileDiff>(`${base}/diff?${new URLSearchParams({path:selected})}`),enabled:!!file,retry:false});
  const refresh=()=>{void changes.refetch();if(file)void diff.refetch();};
  const select=(item:ChangedFile)=>setSelected(item.path);
  return <section className="changes-panel" aria-label="Read-only code changes">
    <div className="section-title"><h2>Current code changes</h2><button className="secondary-button" disabled={changes.isFetching||diff.isFetching} onClick={refresh}>Refresh code changes</button></div>
    <p className="muted">Reads the Git status of the current workspace, which is not the same as the changes owned by a specific Task or Run. This page does not stage, commit, push or overwrite files.</p>
    <Failure error={changes.error}/>
    {changes.isPending&&!changes.error&&<p className="muted">Reading code changes…</p>}
    {changes.data?.status==='not_repository'&&<p className="hint">The current workspace is not a readable Git repository; no repository is initialized automatically.</p>}
    {changes.data?.status==='unavailable'&&<p className="error-box" role="alert">Code changes cannot be read.{changes.data.reason??'Check local Git and repository status.'}</p>}
    {changes.data?.truncated&&<p className="hint">The file list is truncated to a bounded result; the status of other files is unknown.</p>}
    {changes.data?.status==='available'&&<p className="hint">Lists only tracked files; untracked files and directories are not enumerated, so this does not mean the whole workspace is clean.</p>}
    {changes.data?.status==='available'&&changes.data.files.length===0&&!changes.data.truncated&&<p className="hint">Tracked files have no uncommitted changes; the status of untracked content is unknown.</p>}
    {changes.data?.status==='available'&&changes.data.files.length>0&&<div className="changes-layout">
      <ul className="changes-files" aria-label="Changed files">{changes.data.files.map(item=><li key={item.path}><button aria-pressed={item.path===selected} onClick={()=>select(item)}>
        <strong>{item.path}</strong>{item.previous_path&&<small>Previous path:{item.previous_path}</small>}
        <span>Staged:{status(item.index_status)}; unstaged:{status(item.worktree_status)}</span>
      </button></li>)}</ul>
      <div className="changes-preview">
        {!file?<p className="muted">Select a file to read its staged or unstaged diff.</p>:<>
          <h3>{file.path}</h3><p className="hint">Working files compared with HEAD (including staged changes); not only unstaged differences.</p>
          <Failure error={diff.error}/>{diff.isPending&&!diff.error&&<p className="muted">Reading file diff…</p>}
          {diff.data?.truncated&&<p className="hint">The diff is truncated and cannot serve as complete file content or complete acceptance evidence.</p>}
          {diff.data?.status==='binary'&&<p className="hint">Binary file; no text diff available.</p>}
          {diff.data?.status==='available'&&(diff.data.text?<pre className="changes-diff" tabIndex={0} aria-label="File diff text"><code>{diff.data.text}</code></pre>:<p className="hint">{diff.data.truncated?'The diff exceeds the display budget; full text is unavailable.':'The working files have no text differences from HEAD; the status may come only from the index.'}</p>)}
        </>}
      </div>
    </div>}
  </section>;
}
