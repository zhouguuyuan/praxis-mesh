import { useState } from 'react';
import { GatewayPools } from './GatewayPools';
import { Marketplace } from './Marketplace';
import { AlertTriangle, RefreshCw, Layers, Plug, Bot } from 'lucide-react';
import './Gateway.css';

import { useGateway, poolLabel, statusText, type SectionStatus, type GatewayView, type QuotaWindow } from './gatewayData';
const sectionText: Record<SectionStatus, string> = { ok: '已读取', error: '读取失败' };
const value = (item: number | string | null | undefined) => item == null ? '未提供' : String(item);
const seconds = (item: number | null) => item == null ? '未知' : `${item.toFixed(1)} 秒`;
const sampled = (item: number) => Number.isFinite(item) ? new Date(item * 1000).toLocaleString('zh-CN') : '未知';

function Status({ value: state }: { value: string }) {
  const tone = state === 'online' || state === 'ok' ? 'good' : state === 'partial' ? 'warning' : state === 'disabled' ? 'neutral' : 'error';
  return <span className={`gateway-status ${tone}`}><i />{statusText[state as GatewayView['status']] ?? sectionText[state as SectionStatus] ?? state}</span>;
}
function Section({ title, status, error, children }: { title: string; status: SectionStatus; error: string | null; children: React.ReactNode }) {
  return <section className="gateway-section"><div className="gateway-section-heading"><h2>{title}</h2><Status value={status} /></div>{error && <p className="gateway-section-error">{error}</p>}{children}</section>;
}
function Empty({ children }: { children: React.ReactNode }) { return <p className="gateway-empty">{children}</p>; }
function QuotaReading({ item, metered }: { item: QuotaWindow; metered: boolean | null }) {
  if (metered === false) return <span className="gateway-unknown">未计量，无法判断额度</span>;
  if (item.source === 'official_unavailable') return <span className="gateway-unknown">官方额度不可用</span>;
  if (item.stale === true) return <span className="gateway-unknown">过期读数{item.fetched_age_s != null ? `（${Math.round(item.fetched_age_s)} 秒前）` : ''}</span>;
  if (metered !== true || item.stale !== false) return <span className="gateway-unknown">计量或读数时效未知</span>;
  if (item.source === 'local_ledger') return <span>本地账本估计：{value(item.used)} / {value(item.limit)}</span>;
  if (item.source === 'official_api' && item.official_percent != null) return <span>已用 {item.official_percent}%</span>;
  return <span className="gateway-unknown">未知</span>;
}

const sections=[['pools','模型池',Layers],['targets','执行目标',Bot],['service','服务连接',Plug]] as const;

type View=typeof sections[number][0];
export function Gateway({children,advice,view,setView}:{children:React.ReactNode;advice:React.ReactNode;view:View;setView:(view:View)=>void}) {
  const [manage,setManage]=useState(false);
  const gateway = useGateway();
  const snapshot = gateway.data;
  return <section className="gateway-page" aria-label="模型调度">
    <div className="routing-switch" role="group" aria-label="调度视图">
      {sections.map(([key,label,Icon])=><button key={key} type="button" aria-pressed={view===key} onClick={()=>setView(key)}><Icon/>{label}</button>)}
    </div>
    {view==='targets'&&(children||<p className="notice">请先连接工作台，再查看执行目标。</p>)}
    {view==='service'&&<div className="desk-block">
      <Marketplace modelService gatewayUrl={gateway.isSuccess?snapshot?.url:null}/>
      <details><summary>工作台网关配置</summary>
        <p>当前地址：<code>{snapshot?.url??(snapshot?.configured===false?'未配置':'未知')}</code></p>
        <p>在工作台启动参数中设置 <code>--gateway-url</code>，使用已核实的本机服务根地址。已有实例请修改原启动配置，不要再启动一份。</p>
      </details>
    </div>}
    {/* 切换视图时保留尚未保存的候选顺序。 */}
    <div hidden={view!=='pools'}>
    <header className="gateway-hero">
      <p className="gateway-lede">运行中的成员与候选配置分开显示。查看状态不会调用模型。</p>
      <button className="secondary-button" type="button" onClick={() => void gateway.refetch()} disabled={gateway.isFetching}><RefreshCw size={15} />{gateway.isFetching ? '读取中…' : '刷新网关状态'}</button>
    </header>
    {gateway.isPending && <p className="gateway-loading">正在读取网关快照…</p>}
    {gateway.isError && !snapshot && <div className="error-box" role="alert"><AlertTriangle size={16} /><span>网关状态读取失败：{gateway.error instanceof Error ? gateway.error.message : String(gateway.error)} <button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>重试</button></span></div>}
    {gateway.isError && snapshot && <div className="gateway-stale" role="alert"><AlertTriangle size={15} />刷新失败，以下内容是已过时的上次快照。<button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>重试</button></div>}
    {snapshot && <>
      {!snapshot.configured ? <section className="gateway-unconfigured"><Status value="disabled" /><h2>网关尚未连接</h2><p>在「服务连接」核对本机服务地址，再为工作台配置 <code>--gateway-url</code>。</p><button className="secondary-button" onClick={()=>setView('service')}>检查服务连接</button></section> : <section className="gateway-overview"><div><span className="gateway-label">连接概况</span><Status value={snapshot.status} /><p>连接正常不代表已通过模型认证或完成任务。</p></div><dl><div><dt>采样时间</dt><dd>{sampled(snapshot.sampled_at)}</dd></div></dl></section>}
      {snapshot.configured && <>
        <button className="primary-button gateway-manage-button" type="button" aria-expanded={manage} onClick={()=>setManage(!manage)}>{manage?'收起模型池管理':'管理 Super / Sub'}</button>
        {manage&&<GatewayPools/>}
        <Section title="模型池" status={snapshot.models.status} error={snapshot.models.error}><p className="gateway-note">按实际调用顺序排列。保存候选不会改变当前顺序。</p><div className="gateway-pools">{snapshot.models.pools.map(pool => <div className="gateway-pool" key={pool.id}><strong>{poolLabel(pool.id)}</strong>{pool.targets.length ? <ul>{pool.targets.map(target => <li key={target.id}><code>{target.id}</code><span>{target.provider ?? target.agent ?? '原生执行'} / {target.model}</span>{target.agent && <small>{target.agent}</small>}</li>)}</ul> : <Empty>暂无运行中的候选目标。</Empty>}</div>)}</div>{!snapshot.models.pools.length && snapshot.models.providers.length > 0 && <Empty>暂无模型池，但仍有 provider 模型目录。</Empty>}{snapshot.models.providers.length > 0 && <details className="gateway-details"><summary>查看 provider 模型目录</summary>{snapshot.models.providers.map(provider => <div className="gateway-provider-models" key={provider.id}><strong>{provider.id}</strong><span>{provider.models.length ? provider.models.join('、') : '模型目录为空'}</span></div>)}</details>}</Section>
        <Section title="额度读数" status={snapshot.quota.status} error={snapshot.quota.error}><div className="table-wrap"><table><thead><tr><th>provider</th><th>窗口</th><th>来源</th><th>读数</th></tr></thead><tbody>{snapshot.quota.providers.flatMap(provider => provider.windows.length ? provider.windows.map(item => <tr key={`${provider.id}-${item.window}`}><td>{provider.id}</td><td>{item.window}</td><td>{item.source || '未知'}{provider.billing ? ` · ${provider.billing}` : ''}</td><td><QuotaReading item={item} metered={provider.metered} /></td></tr>) : <tr key={provider.id}><td>{provider.id}</td><td>未报告窗口</td><td>{provider.billing || '未知'}</td><td>{provider.metered===false?'未计量，无法判断额度':'额度未知'}</td></tr>)}</tbody></table></div>{!snapshot.quota.providers.length && <Empty>{snapshot.quota.status==='error'?'额度状态未知，不能据此判断充足。':'未报告额度窗口；不能据此判断充足。'}</Empty>}</Section>
        <Section title="调用尝试" status={snapshot.health.status} error={snapshot.health.error}><div className="gateway-call-columns"><div><h3>当前调用</h3>{snapshot.health.active.length ? snapshot.health.active.map((call,index) => <div className="gateway-call" key={`${call.alias}-${index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.phase} · {seconds(call.elapsed_s)}</small></div>) : snapshot.health.status === 'error' ? <Empty>当前调用状态不可用，不能据此判断空闲。</Empty> : <Empty>暂无当前调用。</Empty>}</div><div><h3>最近尝试 <small>最多 10 条</small></h3>{snapshot.health.recent.slice(-10).reverse().map((call, index) => <div className="gateway-call" key={`${call.alias}-${call.ts ?? index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.status == null?'未报告请求状态':`HTTP ${call.status}`} · {call.error_class || (call.status!=null&&call.status<400?'已返回':'未提供错误分类')} · {seconds(call.latency_s)}</small></div>)}{!snapshot.health.recent.length && <Empty>{snapshot.health.status==='error'?'最近尝试状态未知。':'暂无调用尝试。'}</Empty>}</div></div><p className="gateway-note">以上是当前网关进程保留的调用尝试，不是 Task 验收结果，也不代表历史总用量或费用。</p>{snapshot.health.usage.length > 0 && <details className="gateway-details"><summary>查看已报告用量</summary><div className="table-wrap"><table><thead><tr><th>provider</th><th>请求 / 错误</th><th>输入 / 输出 tokens</th><th>缓存读取</th></tr></thead><tbody>{snapshot.health.usage.map(item => <tr key={item.provider}><td>{item.provider}</td><td>{value(item.requests)} / {value(item.errors)}</td><td>{value(item.input_tokens)} / {value(item.output_tokens)}</td><td>{value(item.cache_read_tokens)}{item.usage_complete !== true && <small className="gateway-unknown">{item.usage_complete===false?'仅已报告部分':'用量完整性未知'}</small>}</td></tr>)}</tbody></table></div></details>}</Section>
      </>}
    </>}
    {advice}
    </div>
  </section>;
}
