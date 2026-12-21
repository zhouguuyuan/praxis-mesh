import { useQuery } from '@tanstack/react-query';
import { ArrowRight, CircleAlert, CircleCheck, Cpu, HardDrive, MemoryStick, RefreshCw } from 'lucide-react';
import { request } from './api';

type Reading = number | null;
type Resources = {
  sampled_at:number; status:string; io_status:string; leases:Reading;
  cpu_available:Reading; effective_cpu:Reading; cpu_busy_units:Reading; cpu_committed:Reading;
  memory_units:Reading; quantum_mb:number; ram_floor_mb:number; memory_available_mb:Reading;
  memory_committed_mb:Reading; memory_hole_mb:Reading; swap_used_pct:Reading;
  memory_pressure_full_avg10:Reading; io_pressure_full_avg10:Reading;
};
function show(n:Reading, unit='') {
  return n==null || !Number.isFinite(n) ? '未知' : `${n.toLocaleString('zh-CN',{maximumFractionDigits:2})}${unit}`;
}
function state(status:string) {
  return status==='OK'?'未阻断':status==='BLOCKED'?'已阻断':'未知';
}
export function Resources({open}:{open?:()=>void}) {
  const query=useQuery({queryKey:['resources'],queryFn:async()=>{
    const data=await request<Resources>('/system/resources');
    if(!Number.isFinite(data.sampled_at))throw new Error('缺少算力采样时间');
    return data;
  },
    refetchInterval:q=>q.state.status==='error'?false:open?30000:10000});
  const r=query.isSuccess?query.data:undefined;
  const available=r && r.memory_units!=null ? r.memory_units*r.quantum_mb : null;
  return <section className="desk-block resources" aria-label="共享算力池">
    <header><Cpu/><h2>本机算力</h2>{open?<button className="quiet-button" onClick={open}>详情 <ArrowRight/></button>:
      <button className="secondary-button" onClick={()=>void query.refetch()} disabled={query.isFetching}><RefreshCw/>刷新读数</button>}</header>
    {query.isPending&&<p>正在读取共享池…</p>}
    {query.isError&&<p role="alert">算力读数不可用。<button className="quiet-button" onClick={()=>void query.refetch()}>重试</button></p>}
    {r&&<>
      <div className="capacity-pair">
        <div><span>可新增 CPU</span><strong>{show(r.cpu_available)}</strong> 单元</div>
        <div><span>可新增内存</span><strong>{show(available==null?null:available/1024)}</strong> GiB</div>
      </div>
      <p className="desk-note">{r.status==='OK'?<CircleCheck/>:<CircleAlert/>}准入{state(r.status)}，活动租约 {show(r.leases)} 份</p>
      {!open&&<>
        <p className="muted">MachinePilot 与平台共用此预算。1 个 CPU 单元对应 1 个逻辑核，内存以 {r.quantum_mb} MiB 为单位。读数不预留资源。</p>
        <div className="capacity-detail">
          <section><h3><Cpu/>处理器</h3><dl>
            <dt>有效容量</dt><dd>{show(r.effective_cpu,' 核')}</dd>
            <dt>采样忙碌量</dt><dd>{show(r.cpu_busy_units,' 核')}</dd>
            <dt>已承诺</dt><dd>{show(r.cpu_committed,' 单元')}</dd>
          </dl></section>
          <section><h3><MemoryStick/>内存</h3><dl>
            <dt>当前可用</dt><dd>{show(r.memory_available_mb,' MiB')}</dd>
            <dt>保护水位</dt><dd>{show(r.ram_floor_mb,' MiB')}</dd>
            <dt>已承诺</dt><dd>{show(r.memory_committed_mb,' MiB')}</dd>
            <dt>承诺中尚未使用</dt><dd>{show(r.memory_hole_mb,' MiB')}</dd>
            <dt>可新增</dt><dd>{show(r.memory_units,' 单元')}</dd>
          </dl></section>
          <section><h3><HardDrive/>系统压力</h3><dl>
            <dt>交换区已用</dt><dd>{show(r.swap_used_pct,'%')}</dd>
            <dt>内存 PSI</dt><dd>{show(r.memory_pressure_full_avg10,'%')}</dd>
            <dt>磁盘 PSI</dt><dd>{show(r.io_pressure_full_avg10,'%')}</dd>
            <dt>重 I/O 准入</dt><dd>{state(r.io_status)}</dd>
          </dl></section>
        </div>
        <p className="hint">可新增内存已扣除保护水位和未用承诺，并向下取整。PSI 是近 10 秒所有任务同时停滞的时间占比。准入未阻断不保证本次申请一定有余量。</p>
      </>}
      <small>采样于 {new Date(r.sampled_at*1000).toLocaleTimeString('zh-CN')}，每 {open?30:10} 秒刷新</small>
    </>}
  </section>;
}
