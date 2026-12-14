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

const statusText: Record<GatewayView['status'], string> = { disabled: 'Not configured', online: 'Online', partial: 'Partially available', unreachable: 'Unreachable' };
const sectionText: Record<SectionStatus, string> = { ok: 'Read', error: 'Read failed' };
const value = (item: number | string | null | undefined) => item == null ? 'Not provided' : String(item);
const seconds = (item: number | null) => item == null ? 'Unknown' : `${item.toFixed(1)} seconds`;
const sampled = (item: number) => Number.isFinite(item) ? new Date(item * 1000).toLocaleString('en-US') : 'Unknown';

function Status({ value: state }: { value: string }) {
  const tone = state === 'online' || state === 'ok' ? 'good' : state === 'partial' ? 'warning' : state === 'disabled' ? 'neutral' : 'error';
  return <span className={`gateway-status ${tone}`}><i />{statusText[state as GatewayView['status']] ?? sectionText[state as SectionStatus] ?? state}</span>;
}
function Section({ title, status, error, children }: { title: string; status: SectionStatus; error: string | null; children: React.ReactNode }) {
  return <section className="gateway-section"><div className="gateway-section-heading"><h2>{title}</h2><Status value={status} /></div>{error && <p className="gateway-section-error">{error}</p>}{children}</section>;
}
function Empty({ children }: { children: React.ReactNode }) { return <p className="gateway-empty">{children}</p>; }
function QuotaReading({ item, metered }: { item: QuotaWindow; metered: boolean | null }) {
  if (metered === false) return <span className="gateway-unknown">Unmetered; quota cannot be determined</span>;
  if (item.source === 'official_unavailable') return <span className="gateway-unknown">Official quota unavailable</span>;
  if (item.stale === true) return <span className="gateway-unknown">Stale reading{item.fetched_age_s != null ? `(${Math.round(item.fetched_age_s)}  seconds ago)` : ''}</span>;
  if (metered !== true || item.stale !== false) return <span className="gateway-unknown">Metering or reading freshness unknown</span>;
  if (item.source === 'local_ledger') return <span>Local ledger estimate:{value(item.used)} / {value(item.limit)}</span>;
  if (item.source === 'official_api' && item.official_percent != null) return <span>Used {item.official_percent}%</span>;
  return <span className="gateway-unknown">Unknown</span>;
}

const poolLabel=(id:string)=>({'agentos-superior':'Super','agentos-subordinate':'Sub'} as Record<string,string>)[id]??id;
export function Gateway() {
  const [manage,setManage]=useState(false);
  const gateway = useQuery({ queryKey: ['gateway'], queryFn: async () => {
    const data=await request<GatewayView>('/gateway');
    if(data.schema!=='praxismesh.gateway-view/1'||typeof data.configured!=='boolean')throw new Error('Incompatible gateway API version; check the platform version.');
    return data;
  }, retry: false });
  const snapshot = gateway.data;
  return <section className="gateway-page" aria-label="Read-only LLM gateway view">
    <header className="gateway-hero">
      <div><h2>Models and gateways</h2><p className="gateway-lede">View the actual running state and manage Super / Sub candidate members and order. Browsing this page never calls a model.</p></div>
      <button className="secondary-button" type="button" onClick={() => void gateway.refetch()} disabled={gateway.isFetching}><RefreshCw size={15} />{gateway.isFetching ? 'Reading…' : 'Refresh gateway status'}</button>
    </header>
    {gateway.isPending && <p className="gateway-loading">Reading gateway snapshot…</p>}
    {gateway.isError && !snapshot && <div className="error-box" role="alert"><AlertTriangle size={16} /><span>Failed to read gateway status:{gateway.error instanceof Error ? gateway.error.message : String(gateway.error)} <button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>Retry</button></span></div>}
    {gateway.isError && snapshot && <div className="gateway-stale" role="alert"><AlertTriangle size={15} />Refresh failed; the last snapshot below is stale.<button className="quiet-button" type="button" onClick={() => void gateway.refetch()}>Retry</button></div>}
    {snapshot && <>
      {!snapshot.configured ? <section className="gateway-unconfigured"><Status value="disabled" /><h2>Gateway not connected yet</h2><p>Not configured is never reported as offline here. After a gateway is configured, the workbench shows its running snapshot.</p><code>praxismesh serve --gateway-url http://127.0.0.1:8000</code></section> : <section className="gateway-overview"><div><span className="gateway-label">Connection overview</span><Status value={snapshot.status} /><p>HTTP Reachable does not mean model authentication succeeded or that tasks completed successfully.</p></div><dl><div><dt>Address</dt><dd>{snapshot.url ?? 'Unknown'}</dd></div><div><dt>Sampled at</dt><dd>{sampled(snapshot.sampled_at)}</dd></div></dl>{snapshot.url && <a className="quiet-button gateway-console" href={`${snapshot.url.replace(/\/$/, '')}/dashboard`} target="_blank" rel="noreferrer noopener">Open gateway console <ExternalLink size={13} /></a>}</section>}
      {snapshot.configured && <>
        <button className="primary-button gateway-manage-button" type="button" aria-expanded={manage} onClick={()=>setManage(!manage)}>{manage?'Collapse pool management':'Manage Super / Sub'}</button>
        {manage&&<GatewayPools/>}
        <Section title="Model pools" status={snapshot.models.status} error={snapshot.models.error}><p className="gateway-note">running snapshot; candidate configuration is not in effect, and pool targets are shown in running order.</p><div className="gateway-pools">{snapshot.models.pools.map(pool => <div className="gateway-pool" key={pool.id}><strong>{poolLabel(pool.id)}</strong>{pool.targets.length ? <ul>{pool.targets.map(target => <li key={target.id}><code>{target.id}</code><span>{target.provider ?? target.agent ?? 'Native execution'} / {target.model}</span>{target.agent && <small>{target.agent}</small>}</li>)}</ul> : <Empty>No candidate targets in the running configuration.</Empty>}</div>)}</div>{!snapshot.models.pools.length && snapshot.models.providers.length > 0 && <Empty>No model pools yet, but a provider model catalog is available.</Empty>}{snapshot.models.providers.length > 0 && <details className="gateway-details"><summary>View provider model catalog</summary>{snapshot.models.providers.map(provider => <div className="gateway-provider-models" key={provider.id}><strong>{provider.id}</strong><span>{provider.models.length ? provider.models.join(', ') : 'Model catalog is empty'}</span></div>)}</details>}</Section>
        <Section title="Quota readings" status={snapshot.quota.status} error={snapshot.quota.error}><div className="table-wrap"><table><thead><tr><th>provider</th><th>Window</th><th>Source</th><th>Reading</th></tr></thead><tbody>{snapshot.quota.providers.flatMap(provider => provider.windows.length ? provider.windows.map(item => <tr key={`${provider.id}-${item.window}`}><td>{provider.id}</td><td>{item.window}</td><td>{item.source || 'Unknown'}{provider.billing ? ` · ${provider.billing}` : ''}</td><td><QuotaReading item={item} metered={provider.metered} /></td></tr>) : <tr key={provider.id}><td>{provider.id}</td><td>No window reported</td><td>{provider.billing || 'Unknown'}</td><td>{provider.metered===false?'Unmetered; quota cannot be determined':'Quota unknown'}</td></tr>)}</tbody></table></div>{!snapshot.quota.providers.length && <Empty>{snapshot.quota.status==='error'?'Quota status unknown; sufficient quota cannot be inferred.':'No quota windows reported; sufficient quota cannot be inferred.'}</Empty>}</Section>
        <Section title="Call attempts" status={snapshot.health.status} error={snapshot.health.error}><div className="gateway-call-columns"><div><h3>Current calls</h3>{snapshot.health.active.length ? snapshot.health.active.map((call,index) => <div className="gateway-call" key={`${call.alias}-${index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.phase} · {seconds(call.elapsed_s)}</small></div>) : snapshot.health.status === 'error' ? <Empty>Current call status unavailable; idleness cannot be inferred.</Empty> : <Empty>No current calls.</Empty>}</div><div><h3>Recent attempts <small>Up to 10 entries</small></h3>{snapshot.health.recent.slice(-10).reverse().map((call, index) => <div className="gateway-call" key={`${call.alias}-${call.ts ?? index}`}><strong>{call.alias}</strong><span>{call.provider} / {call.model}</span><small>{call.status == null?'Request status not reported':`HTTP ${call.status}`} · {call.error_class || (call.status!=null&&call.status<400?'Returned':'No error classification provided')} · {seconds(call.latency_s)}</small></div>)}{!snapshot.health.recent.length && <Empty>{snapshot.health.status==='error'?'Recent attempt status unknown.':'No call attempts.'}</Empty>}</div></div><p className="gateway-note">These are call attempts retained by the current gateway process; they are not Task acceptance results and do not represent historical total usage or cost.</p>{snapshot.health.usage.length > 0 && <details className="gateway-details"><summary>View reported usage</summary><div className="table-wrap"><table><thead><tr><th>provider</th><th>Requests / errors</th><th>Input / output tokens</th><th>Cache reads</th></tr></thead><tbody>{snapshot.health.usage.map(item => <tr key={item.provider}><td>{item.provider}</td><td>{value(item.requests)} / {value(item.errors)}</td><td>{value(item.input_tokens)} / {value(item.output_tokens)}</td><td>{value(item.cache_read_tokens)}{item.usage_complete !== true && <small className="gateway-unknown">{item.usage_complete===false?'Reported portion only':'Usage completeness unknown'}</small>}</td></tr>)}</tbody></table></div></details>}</Section>
      </>}
    </>}
  </section>;
}
