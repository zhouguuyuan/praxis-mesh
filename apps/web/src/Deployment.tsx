import {useState} from 'react';
import {useQuery} from '@tanstack/react-query';
import {request} from './api';

type Snapshot = {
  schema:string;
  scenario:string; install_method:string; data_home:string;
  versions:{installed:string|null;running:string|null};
  listen:{url:string;exposure:string};
  service:{manager:string;unit:string;managed:boolean|null;active:string;enabled:string;linger:string};
  problems:{code:string;message:string;fix:string}[];
  commands:Record<string,string>;
};
const labels:Record<string,string>={open:'Open workbench',tunnel:'SSH tunnel (run locally)',remote_login:'One-time sign-in (run on the service host)',restart:'Restart',logs:'Logs',upgrade:'Upgrade',rollback:'Roll back',uninstall:'Uninstall service (keep data)',install_service:'Install persistent service',foreground:'Foreground without systemd',health:'Diagnostics and health check'};
async function readSnapshot(){
  const data=await request<Snapshot>('/system/deployment');
  if(!data||data.schema!=='praxismesh.deployment/1'
    ||![data.versions,data.listen,data.service,data.commands].every(value=>value&&typeof value==='object'&&!Array.isArray(value))
    ||!Array.isArray(data.problems)||!data.problems.every(value=>value&&typeof value==='object')){
    throw new Error('Incompatible deployment status response. Check client and server versions');
  }
  return data;
}
export function Deployment(){
  const [copy,setCopy]=useState('');
  const query=useQuery({queryKey:['deployment'],queryFn:readSnapshot,retry:false});
  const data=query.data;
  return <section className="settings-panel" aria-label="Deployment and system"><div className="section-title"><h2>Deployment and system</h2><button className="secondary-button" disabled={query.isFetching} onClick={()=>void query.refetch()}>{query.isFetching?'Checking…':'Check again'}</button></div>
    <p className="muted">This read-only snapshot does not change settings, publish plugins or restart services. Service health does not establish model task success.</p>
    {query.isError?<p role="alert">Deployment check failed: {query.error.message}. On the service host, run <code>praxismesh doctor</code>.</p>:query.isPending?<p role="status">Reading deployment status…</p>:data&&<>
      <dl style={{display:'block'}}>{[['Running / installed versions',`${data.versions.running??'unknown'} / ${data.versions.installed??'unknown'}`],['Scenario / installation',`${data.scenario} / ${data.install_method}`],['Listener (service host)',`${data.listen.url} (${data.listen.exposure})`],['Data directory',data.data_home],['Service manager',data.service.manager],['Service / ownership',`${data.service.unit} / ${data.service.managed===true?'This instance':data.service.managed===false?'Another instance':'Unregistered or unknown'}`],['Active / enabled / linger',`${data.service.active} / ${data.service.enabled} / ${data.service.linger}`]].map(([key,value])=><div key={key} style={{display:'grid',gridTemplateColumns:'minmax(96px,.8fr) minmax(0,1.5fr)',gap:12,marginBottom:16}}><dt>{key}</dt><dd style={{overflowWrap:'anywhere'}}>{value}</dd></div>)}</dl>
      {data.problems.map(problem=><p key={problem.code} role="status">{problem.message}<br/>{problem.fix}</p>)}
      <details><summary>Deployment, remote access and maintenance commands</summary><p className="hint">Verify the instance directory and port. Use an SSH tunnel; never expose the management interface publicly. Stop the service and back up SQLite and artifacts before upgrading. These commands do not run automatically.</p>{Object.entries(data.commands).map(([key,command])=><div key={key}><h3>{labels[key]??key}</h3><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{command}</pre><button className="quiet-button" onClick={async()=>{try{await navigator.clipboard.writeText(command);setCopy('Copied, not executed.');}catch{setCopy('Copy failed. Select the command manually.');}}}>Copy</button></div>)}</details>
    </>}
    <p role="status">{copy}</p>
  </section>;
}
