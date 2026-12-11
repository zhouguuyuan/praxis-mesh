import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { GatewayPools } from './GatewayPools';
import { AlertTriangle, ExternalLink, RefreshCw } from 'lucide-react';
import { request } from './api';
import './Gateway.css';

type SectionStatus = 'ok' | 'error';
type GatewayView = {
  schema: string; configured: boolean; url: string | null; sampled_at: number;
  status: 'disabled' | 'online' | 'partial' | 'unreachable';
  health: { status: SectionStatus; error: string | null; active: ActiveCall[]; recent: RecentCall[]; usage: Usage[] };
  models: { status: SectionStatus; error: string | null; providers: Provider[]; pools: Pool[] };
  quota: { status: SectionStatus; error: string | null; providers: QuotaProvider[] };
};
type ActiveCall = { alias: string; provider: string; model: string; phase: string; elapsed_s: number | null };
type RecentCall = { ts: number | null; alias: string; provider: string; model: string; status: number | null; error_class: string; latency_s: number | null };
type Usage = { provider: string; requests: number | null; errors: number | null; input_tokens: number | null; output_tokens: number | null; cache_read_tokens: number | null; usage_complete: boolean | null };
type Provider = { id: string; models: string[] };
type Pool = { id: string; targets: { id: string; model: string; provider: string | null; agent: string | null }[] };
type QuotaProvider = { id: string; billing: string; metered: boolean | null; windows: QuotaWindow[] };
type QuotaWindow = { window: string; source: string; stale: boolean | null; official_percent: number | null; used: number | null; limit: number | null; remaining: number | null; reset_in_s: number | null; fetched_age_s: number | null };

const statusText: Record<GatewayView['status'], string> = { disabled: '未配置', online: '在线', partial: '部分可用', unreachable: '无法连接' };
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

const poolLabel=(id:string)=>({'agentos-superior':'Super','agentos-subordinate':'Sub'} as Record<string,string>)[id]??id;
export function Gateway() {
  const [manage,setManage]=useState(false);
  const gateway = useQuery({ queryKey: ['gateway'], queryFn: async () => {
    const data=await request<GatewayView>('/gateway');
    if(data.schema!=='praxismesh.gateway-view/1'||typeof data.configured!=='boolean')throw new Error('网关接口版本不兼容，请检查平台版本。');
    return data;
  }, retry: false });
  const snapshot = gateway.data;
  return <section className="gateway-page" aria-label="LLM 网关只读视图">
    <header className="gateway-hero">
      <div><h2>模型与网关</h2><p className="gateway-lede">查看实际运行状态，管理 Super / Sub 的候选成员与顺序。浏览此页不会调用模型。</p></div>
      <button className="secondary-button" type="button" onClick={() => void gateway.refetch()} disabled={gateway.isFetching}><RefreshCw size={15} />{gateway.isFetching ? '读取中…' : '刷新网关状态'}</button>
    </header>
    {gateway.isPending && <p className="gateway-loading">正在读取网关快照…</p>}
    {gateway.isError && !snapshot && <div className="error-box" role="alert"><AlertTriangle size={16} /><span>网关状态读取失败：{gateway.error instanceof Error ? gateway.error.message : String(gateway.error)} <button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>重试</button></span></div>}
    {gateway.isError && snapshot && <div className="gateway-stale" role="alert"><AlertTriangle size={15} />刷新失败，以下内容是已过时的上次快照。<button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>重试</button></div>}
    {snapshot && <>
      {!snapshot.configured ? <section className="gateway-unconfigured"><Status value="disabled" /><h2>网关尚未连接</h2><p>这里不会把未配置误称为离线。配置网关后，工作台才会展示它的运行快照。</p><code>praxismesh serve --gateway-url http://127.0.0.1:8000</code></section> : <section className="gateway-overview"><div><span className="gateway-label">连接概况</span><Status value={snapshot.status} /><p>HTTP 可达不代表模型认证成功，也不代表任务已成功完成。</p></div><dl><div><dt>地址</dt><dd>{snapshot.url ?? '未知'}</dd></div><div><dt>采样时间</dt><dd>{sampled(snapshot.sampled_at)}</dd></div></dl>{snapshot.url && <a className="quiet-button gateway-console" href={`${snapshot.url.replace(/\/$/, '')}/dashboard`} target="_blank" rel="noreferrer noopener">打开原网关控制台 <ExternalLink size={13} /></a>}</section>}
      {snapshot.configured && <>
        <button className="primary-button gateway-manage-button" type="button" aria-expanded={manage} onClick={()=>setManage(!manage)}>{manage?'收起模型池管理':'管理 Super / Sub'}</button>
        {manage&&<GatewayPools/>}
        <Section title="模型池" status={snapshot.models.status} error={snapshot.models.error}><p className="gateway-note">运行快照；候选配置不代表已生效，池内目标按运行顺序展示。</p><div className="gateway-pools">{snapshot.models.pools.map(pool => <div className="gateway-pool" key={pool.id}><strong>{poolLabel(pool.id)}</strong>{pool.targets.length ? <ul>{pool.targets.map(target => <li key={target.id}><code>{target.id}</code><span>{target.provider ?? target.agent ?? '原生执行'} / {target.model}</span>{target.agent && <small>{target.agent}</small>}</li>)}</ul> : <Empty>暂无运行中的候选目标。</Empty>}</div>)}</div>{!snapshot.models.pools.length && snapshot.models.providers.length > 0 && <Empty>暂无模型池，但仍有 provider 模型目录。</Empty>}{snapshot.models.providers.length > 0 && <details className="gateway-details"><summary>查看 provider 模型目录</summary>{snapshot.models.providers.map(provider => <div className="gateway-provider-models" key={provider.id}><strong>{provider.id}</strong><span>{provider.models.length ? provider.models.join('、') : '模型目录为空'}</span></div>)}</details>}</Section>
        <Section title="额度读数" status={snapshot.quota.status} error={snapshot.quota.error}><div className="table-wrap"><table><thead><tr><th>provider</th><th>窗口</th><th>来源</th><th>读数</th></tr></thead><tbody>{snapshot.quota.providers.flatMap(provider => provider.windows.length ? provider.windows.map(item => <tr key={`${provider.id}-${item.window}`}><td>{provider.id}</td><td>{item.window}</td><td>{item.source || '未知'}{provider.billing ? ` · ${provider.billing}` : ''}</td><td><QuotaReading item={item} metered={provider.metered} /></td></tr>) : <tr key={provider.id}><td>{provider.id}</td><td>未报告窗口</td><td>{provider.billing || '未知'}</td><td>{provider.metered===false?'未计量，无法判断额度':'额度未知'}</td></tr>)}</tbody></table></div>{!snapshot.quota.providers.length && <Empty>{snapshot.quota.status==='error'?'额度状态未知，不能据此判断充足。':'未报告额度窗口；不能据此判断充足。'}</Empty>}</Section>
        <Section title="调用尝试" status={snapshot.health.status} error={snapshot.health.error}><div className="gateway-call-columns"><div><h3>当前调用</h3>{snapshot.health.active.length ? snapshot.health.active.map((call,index) => <div className="gateway-call" key={`${call.alias}-${index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.phase} · {seconds(call.elapsed_s)}</small></div>) : snapshot.health.status === 'error' ? <Empty>当前调用状态不可用，不能据此判断空闲。</Empty> : <Empty>暂无当前调用。</Empty>}</div><div><h3>最近尝试 <small>最多 10 条</small></h3>{snapshot.health.recent.slice(-10).reverse().map((call, index) => <div className="gateway-call" key={`${call.alias}-${call.ts ?? index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.status == null?'未报告请求状态':`HTTP ${call.status}`} · {call.error_class || (call.status!=null&&call.status<400?'已返回':'未提供错误分类')} · {seconds(call.latency_s)}</small></div>)}{!snapshot.health.recent.length && <Empty>{snapshot.health.status==='error'?'最近尝试状态未知。':'暂无调用尝试。'}</Empty>}</div></div><p className="gateway-note">以上是当前网关进程保留的调用尝试，不是 Task 验收结果，也不代表历史总用量或费用。</p>{snapshot.health.usage.length > 0 && <details className="gateway-details"><summary>查看已报告用量</summary><div className="table-wrap"><table><thead><tr><th>provider</th><th>请求 / 错误</th><th>输入 / 输出 tokens</th><th>缓存读取</th></tr></thead><tbody>{snapshot.health.usage.map(item => <tr key={item.provider}><td>{item.provider}</td><td>{value(item.requests)} / {value(item.errors)}</td><td>{value(item.input_tokens)} / {value(item.output_tokens)}</td><td>{value(item.cache_read_tokens)}{item.usage_complete !== true && <small className="gateway-unknown">{item.usage_complete===false?'仅已报告部分':'用量完整性未知'}</small>}</td></tr>)}</tbody></table></div></details>}</Section>
      </>}
    </>}
  </section>;
}
