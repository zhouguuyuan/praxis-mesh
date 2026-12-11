import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { request } from './api';
import './Marketplace.css';

interface Entry { id:string;repository:string;revision:string;version:string;description:string;deployment_permissions:string[] }
interface Service { status:string;running?:boolean;url?:string;provider_status?:string }
interface Installed { id:string;enabled:boolean;source?:{deployment?:{service_state?:Service}} }
interface Deployment { status:string;service?:Service;changed:boolean }

export function Marketplace() {
  const cache=useQueryClient();
  const [selected,setSelected]=useState<Entry>();
  const [grants,setGrants]=useState<string[]>([]);
  const entries=useQuery({queryKey:['plugin-marketplace'],queryFn:()=>request<{plugins:Entry[]}>('/plugins/marketplace')});
  const installed=useQuery({queryKey:['plugins'],queryFn:()=>request<{plugins:Installed[];profile:string}>('/plugins')});
  const refresh=()=>{void cache.invalidateQueries({queryKey:['plugins']});void cache.invalidateQueries({queryKey:['capabilities']});};
  const deploy=useMutation({mutationFn:(entry:Entry)=>request<Deployment>(`/plugins/${encodeURIComponent(entry.id)}/deploy`,
    {method:'POST',body:JSON.stringify({granted_permissions:grants})}),onSuccess:()=>{setSelected(undefined);refresh();}});
  const service=useMutation({mutationFn:({id,action}:{id:string;action:'on'|'off'|'status'})=>request<Service>(`/plugins/${encodeURIComponent(id)}/service/${action}`,{method:'POST'}),onSuccess:refresh});
  const error=entries.error??deploy.error??service.error;
  return <section aria-label="插件市场">
    <h2>插件市场</h2>
    <p className="muted">独立项目，按需接入。部署会安装专有环境并启动插件自己的本机服务，不接管已有配置。</p>
    {error&&<p role="alert" className="error-box">{error instanceof Error?error.message:String(error)}</p>}
    {entries.isPending&&<p className="notice">正在读取固定版本市场索引…</p>}
    {entries.data?.plugins.map(entry=>{
      const current=installed.data?.plugins.find(plugin=>plugin.id===entry.id);
      const deployed=current?.source?.deployment;
      const observed=service.variables?.id===entry.id&&service.isSuccess?service.data:deployed?.service_state;
      return <article className="marketplace-entry" key={entry.id}>
        <div><h3>{entry.id==='orchestra'?'Orchestra':entry.id}</h3><p>{entry.description}</p>
          <p className="hint">独立 MIT 项目 · 版本 {entry.version} · 固定提交 {entry.revision.slice(0,12)}</p>
          <a href={`https://github.com/${entry.repository}`} target="_blank" rel="noreferrer">查看独立源码与许可</a>
          {deployed&&<p role="status">{observed?.status==='ready'?'本机服务已就绪':observed?.status==='off'?'服务已停止':'软件已部署，服务状态待确认'}；Provider 与模型任务尚未验收。</p>}
          {observed?.url&&<p className="hint">本机地址：{observed.url} {observed.status==='ready'&&<a href={observed.url} target="_blank" rel="noreferrer">打开 Orchestra 控制台</a>}</p>}
        </div>
        <div className="actions">
          {!deployed&&<button className="primary-button" disabled={deploy.isPending} onClick={()=>{setSelected(entry);setGrants([]);}}>部署并启用</button>}
          {deployed&&<><button className="primary-button" disabled={service.isPending||!current?.enabled} onClick={()=>service.mutate({id:entry.id,action:'on'})}>启用服务</button>
            <button className="secondary-button" disabled={service.isPending} onClick={()=>service.mutate({id:entry.id,action:'off'})}>停用服务</button>
            <button className="quiet-button" disabled={service.isPending} onClick={()=>service.mutate({id:entry.id,action:'status'})}>刷新状态</button></>}
        </div>
      </article>;
    })}
    {deploy.isPending&&<p role="status" className="notice">正在下载固定源码、安装隔离依赖并检查本机服务，请勿重复提交。失败会保留私有日志。</p>}
    {deploy.isSuccess&&<p role="status" className="notice">软件和平台适配已部署。尚未接入账号和模型目标；不会自动导入生产配置。</p>}
    <Dialog.Root open={!!selected} onOpenChange={open=>{if(!open&&!deploy.isPending)setSelected(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>部署 {selected?.id==='orchestra'?'Orchestra':selected?.id}</Dialog.Title>
      <Dialog.Description>此操作将联网安装所选固定版本的软件及依赖，创建独立 Python 环境和用户级常驻服务。不会覆盖已有客户端设置、生产配置或认证。请明确授予所需权限。</Dialog.Description>
      {selected?.deployment_permissions.map(permission=><label className="permission-choice" key={permission}><input type="checkbox" checked={grants.includes(permission)} onChange={event=>setGrants(current=>event.target.checked?[...current,permission]:current.filter(value=>value!==permission))}/>{permission}</label>)}
      <p className="hint">软件部署成功不等于 Provider 登录或模型执行成功。后续任务仍遵守原生 Harness 权限。</p>
      {deploy.error&&<p role="alert">{deploy.error instanceof Error?deploy.error.message:String(deploy.error)}</p>}
      <button className="primary-button" disabled={deploy.isPending||!selected||selected.deployment_permissions.some(permission=>!grants.includes(permission))} onClick={()=>selected&&deploy.mutate(selected)}>{deploy.isPending?'正在部署…':'部署并启用'}</button>
      <Dialog.Close className="quiet-button" disabled={deploy.isPending}>取消</Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
