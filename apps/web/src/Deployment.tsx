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
const labels:Record<string,string>={open:'打开工作台',tunnel:'SSH 隧道（在本地电脑执行）',remote_login:'一次性登录（在服务主机执行）',restart:'重启',logs:'日志',upgrade:'升级',rollback:'回滚',uninstall:'卸载服务（保留数据）',install_service:'安装常驻服务',foreground:'无 systemd 前台运行',health:'诊断与健康检查'};
async function readSnapshot(){
  const data=await request<Snapshot>('/system/deployment');
  if(!data||data.schema!=='praxismesh.deployment/1'
    ||![data.versions,data.listen,data.service,data.commands].every(value=>value&&typeof value==='object'&&!Array.isArray(value))
    ||!Array.isArray(data.problems)||!data.problems.every(value=>value&&typeof value==='object')){
    throw new Error('部署状态响应格式不兼容，请核对前后端版本');
  }
  return data;
}
export function Deployment(){
  const [copy,setCopy]=useState('');
  const query=useQuery({queryKey:['deployment'],queryFn:readSnapshot,retry:false});
  const data=query.data;
  return <section className="settings-panel" aria-label="部署与系统"><div className="section-title"><h2>部署与系统</h2><button className="secondary-button" disabled={query.isFetching} onClick={()=>void query.refetch()}>{query.isFetching?'检查中…':'重新检查'}</button></div>
    <p className="muted">这是服务主机的只读快照，不会修改配置、发布插件或重启。服务健康不代表模型任务已经成功。</p>
    {query.isError?<p role="alert">部署检查失败：{query.error.message}。请在服务主机运行 <code>praxismesh doctor</code>。</p>:query.isPending?<p role="status">正在读取部署状态…</p>:data&&<>
      <dl style={{display:'block'}}>{[['运行 / 安装版本',`${data.versions.running??'未知'} / ${data.versions.installed??'未知'}`],['场景 / 安装方式',`${data.scenario} / ${data.install_method}`],['监听（服务主机）',`${data.listen.url} (${data.listen.exposure})`],['数据目录',data.data_home],['服务管理器',data.service.manager],['服务 / 所有权',`${data.service.unit} / ${data.service.managed===true?'本实例':data.service.managed===false?'非本实例':'未登记或未知'}`],['运行 / 自启 / linger',`${data.service.active} / ${data.service.enabled} / ${data.service.linger}`]].map(([key,value])=><div key={key} style={{display:'grid',gridTemplateColumns:'minmax(96px,.8fr) minmax(0,1.5fr)',gap:12,marginBottom:16}}><dt>{key}</dt><dd style={{overflowWrap:'anywhere'}}>{value}</dd></div>)}</dl>
      {data.problems.map(problem=><p key={problem.code} role="status">{problem.message}<br/>{problem.fix}</p>)}
      <details><summary>部署、远程访问与维护命令</summary><p className="hint">先核对实例目录和端口；远程访问只用 SSH 隧道，不将本机管理面反代到公网。升级前备份 SQLite 与成果目录，先停止服务；不会自动执行下列命令。</p>{Object.entries(data.commands).map(([key,command])=><div key={key}><h3>{labels[key]??key}</h3><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{command}</pre><button className="quiet-button" onClick={async()=>{try{await navigator.clipboard.writeText(command);setCopy('已复制，未执行。');}catch{setCopy('复制失败，请手动选择命令。');}}}>复制</button></div>)}</details>
    </>}
    <p role="status">{copy}</p>
  </section>;
}
