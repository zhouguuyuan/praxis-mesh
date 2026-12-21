import { useState } from 'react';
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import * as Dialog from '@radix-ui/react-dialog';
import { request } from './api';
import './Marketplace.css';

interface Entry { id:string;repository:string;revision:string;version:string;description:string;deployment_permissions:string[] }
interface Service { owner?:string;status:string;running?:boolean;url?:string;provider_status?:string }
interface Installed { id:string;version:string;enabled:boolean;source?:{deployment?:{service_state?:Service;previous_version?:string;runtime?:{native?:unknown}}} }
interface Deployment { status:string;service?:Service;changed:boolean }
interface Selection { entry:Entry;action:'deploy'|'upgrade'|'activate';version:string }

export function Marketplace({onGateway}:{onGateway:()=>void}) {
  const cache=useQueryClient();
  const [selected,setSelected]=useState<Selection>();
  const [grants,setGrants]=useState<string[]>([]);
  const [installOnly,setInstallOnly]=useState(false);
  const entries=useQuery({queryKey:['plugin-marketplace'],queryFn:()=>request<{plugins:Entry[]}>('/plugins/marketplace')});
  const installed=useQuery({queryKey:['plugins'],queryFn:()=>request<{plugins:Installed[];profile:string}>('/plugins')});
  const refresh=async()=>{await Promise.all([
    cache.invalidateQueries({queryKey:['plugins']}),cache.invalidateQueries({queryKey:['capabilities']}),
    cache.invalidateQueries({queryKey:['gateway']}),cache.invalidateQueries({queryKey:['runtimes']}),
    cache.invalidateQueries({queryKey:['plugin-execution-targets']}),
    cache.invalidateQueries({queryKey:['plugin-native-channels']}),
  ]);};
  const service=useMutation({mutationFn:({id,action}:{id:string;action:'on'|'off'|'status'})=>request<Service>(`/plugins/${encodeURIComponent(id)}/service/${action}`,{method:'POST'}),onSuccess:refresh});
  const operation=useMutation({mutationFn:({entry,action,version}:Selection)=>request<Deployment>(`/plugins/${encodeURIComponent(entry.id)}/${action}`,
    {method:'POST',body:JSON.stringify({granted_permissions:grants,...(action==='deploy'&&installOnly?{start_service:false}:{}),...(action!=='deploy'?{version}:{}),...(action==='upgrade'?{revision:entry.revision}:{})})}),
    onSuccess:async()=>{service.reset();await refresh();setSelected(undefined);},
    onError:async()=>{service.reset();await refresh();},
  });
  const busy=operation.isPending||service.isPending;
  const choose=(entry:Entry,action:Selection['action'],version=entry.version)=>{
    operation.reset();setGrants([]);setInstallOnly(false);setSelected({entry,action,version});
  };
  const error=entries.error??installed.error??operation.error??service.error;
  const actionLabel=selected?.action==='upgrade'?`升级到 ${selected.version}`:selected?.action==='activate'?`切回 ${selected.version}`:installOnly?'仅安装执行器':'部署并启用';
  return <section aria-label="插件市场">
    <h2>插件市场</h2>
    <p className="muted">独立项目，按需接入。部署会安装专有环境（可选仅安装不启动常驻服务，免网关原生模式在服务停止时仍可用），不接管已有配置。</p>
    {error&&<p role="alert" className="error-box">{error instanceof Error?error.message:String(error)}</p>}
    {entries.isPending&&<p className="notice">正在读取固定版本市场索引…</p>}
    {entries.data?.plugins.map(entry=>{
      const current=installed.data?.plugins.find(plugin=>plugin.id===entry.id);
      const deployed=current?.source?.deployment;
      const observed=service.variables?.id===entry.id&&service.isSuccess?service.data:deployed?.service_state;
      const external=deployed?.service_state?.owner==='external';
      const previous=deployed?.previous_version;
      return <article className="marketplace-entry" key={entry.id}>
        <div><h3>{entry.id==='orchestra'?'Orchestra':entry.id}</h3><p>{entry.description}</p>
          <p className="hint">独立 MIT 项目 · 版本 {entry.version} · 固定提交 {entry.revision.slice(0,12)}</p>
          <a href={`https://github.com/${entry.repository}`} target="_blank" rel="noreferrer">查看独立源码与许可</a>
          {deployed&&<p className="hint">已部署版本 {current.version}</p>}
          {deployed&&<p role="status">{service.variables?.id===entry.id&&service.isError?'状态刷新失败':observed?.status==='ready'?'上次检查：本机服务已就绪':observed?.status==='off'?'服务已停止':observed?.status==='not_started'?'仅安装执行器，服务未启动':'软件已部署，服务状态待确认'}{!!deployed.runtime?.native&&'；此版本声明免网关原生任务，仍须检查本机 CLI 与原生权限'}；Provider 与模型任务尚未验收。</p>}
          {external&&<p className="hint">已绑定独立实例，启停与升级由实例管理。</p>}
          {observed?.url&&<button className="quiet-button" onClick={onGateway}>查看网关与模型池</button>}
          {!external&&observed?.url&&<p className="hint">{observed.url} {observed.status==='ready'&&<a href={observed.url} target="_blank" rel="noreferrer">打开 Orchestra 控制台</a>}</p>}
        </div>
        <div className="actions">
          {!deployed&&<button className="primary-button" disabled={busy||installed.isPending||!!installed.error} onClick={()=>choose(entry,'deploy')}>部署并启用</button>}
          {deployed&&<>
            {!external&&current.version!==entry.version&&<button className="primary-button" disabled={busy} onClick={()=>choose(entry,'upgrade')}>升级到 {entry.version}</button>}
            {!external&&previous&&previous!==current.version&&<button className="secondary-button" disabled={busy} onClick={()=>choose(entry,'activate',previous)}>切回 {previous}</button>}
            {!external&&<>
            <button className="primary-button" disabled={busy||!current.enabled} onClick={()=>service.mutate({id:entry.id,action:'on'})}>启用服务</button>
            <button className="secondary-button" disabled={busy} onClick={()=>service.mutate({id:entry.id,action:'off'})}>停用服务</button>
            </>}
            <button className="quiet-button" disabled={busy} onClick={()=>service.mutate({id:entry.id,action:'status'})}>刷新状态</button>
          </>}
        </div>
      </article>;
    })}
    {operation.isPending&&<p role="status" className="notice">正在准备所选版本并检查自有服务，请勿重复提交。失败会保留私有日志；恢复结果以实际收据为准。</p>}
    {operation.isSuccess&&<p role="status" className="notice">所选版本操作已完成。软件就绪不等于账号认证或模型任务已验收；不会自动导入生产配置。</p>}
    <Dialog.Root open={!!selected} onOpenChange={open=>{if(!open&&!busy)setSelected(undefined);}}><Dialog.Portal><Dialog.Overlay className="dialog-overlay"/><Dialog.Content className="dialog-content">
      <Dialog.Title>{selected?.action==='deploy'?'部署 ':''}{selected?.action==='deploy'?(selected.entry.id==='orchestra'?'Orchestra':selected.entry.id):actionLabel}</Dialog.Title>
      <Dialog.Description>{selected?.action==='deploy'?(installOnly?'此操作将联网安装所选固定版本的软件及依赖，创建独立 Python 环境，不启动或创建常驻服务；免网关原生任务仍可在本机服务停止时使用。不会覆盖已有客户端设置、生产配置或认证。':'此操作将联网安装所选固定版本的软件及依赖，创建独立 Python 环境和用户级常驻服务。不会覆盖已有客户端设置、生产配置或认证。'):'升级先联网安装并校验固定版本；切回只使用已部署环境。切换会停止插件旧服务，沿用现有插件配置，新版本服务使用独立账本，不迁移旧账本。旧环境与数据保留；原来停止的服务不会自动启动。切换失败时尝试恢复旧版，恢复失败会明确报告。'}请明确授予所需权限。</Dialog.Description>
      {selected?.entry.deployment_permissions.map(permission=><label className="permission-choice" key={permission}><input type="checkbox" checked={grants.includes(permission)} disabled={busy} onChange={event=>setGrants(current=>event.target.checked?[...current,permission]:current.filter(value=>value!==permission))}/>{permission}</label>)}
      {selected?.action==='deploy'&&<label className="permission-choice"><input type="checkbox" checked={installOnly} disabled={busy} onChange={event=>setInstallOnly(event.target.checked)}/>仅安装执行器，不启动服务</label>}
      <p className="hint">软件部署成功不等于 Provider 登录或模型执行成功。后续任务仍遵守原生 Harness 权限。</p>
      {operation.error&&<p role="alert">{operation.error instanceof Error?operation.error.message:String(operation.error)}</p>}
      <button className="primary-button" disabled={busy||!selected||selected.entry.deployment_permissions.some(permission=>!grants.includes(permission))} onClick={()=>selected&&operation.mutate(selected)}>{operation.isPending?'正在处理…':actionLabel}</button>
      <Dialog.Close className="quiet-button" disabled={busy}>取消</Dialog.Close>
    </Dialog.Content></Dialog.Portal></Dialog.Root>
  </section>;
}
