import {useState} from 'react';
import {useQuery} from '@tanstack/react-query';
import {request} from './api';
import './Changes.css';

type ChangedFile={path:string;index_status:string;worktree_status:string;previous_path?:string};
type ChangeList={status:'available'|'not_repository'|'unavailable';files:ChangedFile[];truncated:boolean;untracked:'not_enumerated';reason?:string};
type FileDiff={status:'available'|'binary';path:string;text:string;truncated:boolean;reason?:string};
const statuses:Record<string,string>={M:'修改',A:'新增',D:'删除',R:'重命名',C:'复制',U:'冲突','?':'未跟踪','!':'忽略',' ':'无变更'};
const status=(code:string)=>statuses[code]??`未识别状态 ${code}`;
function Failure({error}:{error:unknown}){return error?<p className="error-box" role="alert">{error instanceof Error?error.message:String(error)}</p>:null;}

export function Changes({workspaceId}:{workspaceId:string}){
  const [selected,setSelected]=useState('');
  const base=`/workspaces/${encodeURIComponent(workspaceId)}/changes`;
  const changes=useQuery({queryKey:['changes',workspaceId],queryFn:()=>request<ChangeList>(base),retry:false});
  const file=changes.data?.files.find(item=>item.path===selected);
  const diff=useQuery({queryKey:['file-diff',workspaceId,selected],queryFn:()=>request<FileDiff>(`${base}/diff?${new URLSearchParams({path:selected})}`),enabled:!!file,retry:false});
  const refresh=()=>{void changes.refetch();if(file)void diff.refetch();};
  const select=(item:ChangedFile)=>setSelected(item.path);
  return <section className="changes-panel" aria-label="只读代码变更">
    <div className="section-title"><h2>当前代码变更</h2><button className="secondary-button" disabled={changes.isFetching||diff.isFetching} onClick={refresh}>刷新代码变更</button></div>
    <p className="muted">读取当前工作空间的 Git 状态，不等于某个 Task 或 Run 的专属改动。此页不暂存、提交、推送或覆盖文件。</p>
    <Failure error={changes.error}/>
    {changes.isPending&&!changes.error&&<p className="muted">正在读取代码变更…</p>}
    {changes.data?.status==='not_repository'&&<p className="hint">当前工作空间不是可读取的 Git 仓库；不会自动初始化仓库。</p>}
    {changes.data?.status==='unavailable'&&<p className="error-box" role="alert">代码变更不可读取。{changes.data.reason??'请检查本机 Git 与仓库状态。'}</p>}
    {changes.data?.truncated&&<p className="hint">文件列表已截断，仅显示有界结果；其他文件的状态未知。</p>}
    {changes.data?.status==='available'&&<p className="hint">只列出已跟踪文件；未跟踪文件与目录未枚举，不代表整个工作空间干净。</p>}
    {changes.data?.status==='available'&&changes.data.files.length===0&&!changes.data.truncated&&<p className="hint">已跟踪文件没有未提交变更；未跟踪内容的状态未知。</p>}
    {changes.data?.status==='available'&&changes.data.files.length>0&&<div className="changes-layout">
      <ul className="changes-files" aria-label="变更文件">{changes.data.files.map(item=><li key={item.path}><button aria-pressed={item.path===selected} onClick={()=>select(item)}>
        <strong>{item.path}</strong>{item.previous_path&&<small>原路径：{item.previous_path}</small>}
        <span>已暂存：{status(item.index_status)}；未暂存：{status(item.worktree_status)}</span>
      </button></li>)}</ul>
      <div className="changes-preview">
        {!file?<p className="muted">选择文件，读取已暂存或未暂存差异。</p>:<>
          <h3>{file.path}</h3><p className="hint">当前工作文件相对 HEAD（含暂存变更）；不是仅未暂存差异。</p>
          <Failure error={diff.error}/>{diff.isPending&&!diff.error&&<p className="muted">正在读取文件差异…</p>}
          {diff.data?.truncated&&<p className="hint">差异已截断，不能作为完整文件内容或完整验收证据。</p>}
          {diff.data?.status==='binary'&&<p className="hint">二进制文件，不提供文本差异。</p>}
          {diff.data?.status==='available'&&(diff.data.text?<pre className="changes-diff" tabIndex={0} aria-label="文件差异文本"><code>{diff.data.text}</code></pre>:<p className="hint">{diff.data.truncated?'差异超过展示预算，未提供完整文本。':'当前工作文件相对 HEAD 没有文本差异；状态可能只来自暂存区。'}</p>)}
        </>}
      </div>
    </div>}
  </section>;
}
