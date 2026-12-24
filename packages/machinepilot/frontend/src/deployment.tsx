import {useEffect, useState} from 'react'
import {api, Json} from './api'
import {ErrorLine} from './ui'

export function Deployment() {
  const [data, setData] = useState<Json|null>(null), [error, setError] = useState(''), [notice, setNotice] = useState('')
  async function load() { setError(''); setData(null); try {setData(await api('/system/deployment'))} catch (e) {setError((e as Error).message)} }
  useEffect(() => {void load()}, [])
  return <section aria-label="部署与诊断"><div className="toolbar"><h2>部署与诊断</h2><button onClick={() => void load()}>重新检查</button></div><p className="muted">只读状态；复制命令不会重启服务或启用业务任务。namespace 可用性仍须单独验证。</p><ErrorLine error={error}/>{!data&&!error&&<p role="status">正在读取部署状态…</p>}{data&&<><dl className="paths">{[['运行 / 安装版本', `${data.running_version??'未知'} / ${data.installed_version??'未知'}`], ['模式',data.mode], ['监听',data.listen], ['数据目录',data.data_home], ['服务',data.unit??'无宿主 unit'], ['启用 / 运行 / linger',`${data.service_manager.enabled} / ${data.service_manager.active} / ${data.service_manager.linger}`]].map(([label,value])=><div key={label}><dt>{label}</dt><dd style={{overflowWrap:'anywhere'}}>{value}</dd></div>)}</dl>{data.diagnostics.map((value:string)=><p className="notice" key={value}>{value}</p>)}<details><summary>远程访问与维护命令</summary>{Object.entries(data.commands).map(([key,value])=><div key={key}><h3>{({doctor:'诊断',foreground:'无调度前台运行',tunnel:'SSH 隧道（在本地电脑执行）',rollback:'恢复旧 Web',logs:'日志'} as Record<string,string>)[key]??key}</h3><pre style={{whiteSpace:'pre-wrap',overflowWrap:'anywhere'}}>{String(value)}</pre><button onClick={async()=>{try{await navigator.clipboard.writeText(String(value));setNotice('已复制，未执行。')}catch{setNotice('复制失败，请手动选择命令。')}}}>复制</button></div>)}</details></>}<p role="status">{notice}</p></section>
}
