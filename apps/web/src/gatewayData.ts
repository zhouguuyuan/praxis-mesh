import { useQuery } from '@tanstack/react-query';
import { request } from './api';

export type SectionStatus = 'ok' | 'error';
export type GatewayView = {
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
export type QuotaWindow = { window: string; source: string; stale: boolean | null; official_percent: number | null; used: number | null; limit: number | null; remaining: number | null; reset_in_s: number | null; fetched_age_s: number | null };

export const statusText: Record<GatewayView['status'], string> = { disabled: '未配置', online: '在线', partial: '部分可用', unreachable: '无法连接' };
export const poolLabel=(id:string)=>({'agentos-superior':'Super','agentos-subordinate':'Sub'} as Record<string,string>)[id]??id;

export function useGateway() {
  return useQuery({ queryKey: ['gateway'], queryFn: async () => {
    const data=await request<GatewayView>('/gateway');
    if(data.schema!=='praxismesh.gateway-view/1'||typeof data.configured!=='boolean')throw new Error('网关接口版本不兼容，请检查平台版本。');
    return data;
  }, retry: false });
}
