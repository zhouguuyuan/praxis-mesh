export interface Workspace {
  id: string; root: string; kind: string; status: string; touched_at: number;
  external_policy?: string;
}
export interface Task {
  id: string; workspace_id: string; slice_id: string; goal: string; status: string;
  created_at: number; context?: string; acceptance?: string[]; constraints?: string[];
}
export interface Run {
  id: string; task_id: string; runtime: string; status: string; session_id?: string;
  process_exit_code?: number | null; result?: Record<string, unknown>; created_at: number;
}
export interface RuntimeInfo {
  id: string; available: boolean; capabilities?: Record<string, boolean | string>;
  executable?: string; reason?: string;
}
export interface ActivityEvent {
  seq: number; kind: string; workspace_id?: string; task_id?: string | null;
  run_id?: string | null; payload?: Record<string, unknown>; created_at: number;
}
export interface Region {
  id: string; path: string; responsibility: string | null; understanding: string;
  file_ids: string[]; dependencies: string[];
  entries: Array<{kind: string; path?: string; command?: string; source?: string}>;
  tests: Array<{path: string; language: string; executed: boolean}>;
  risk_assessment: string;
}
export interface ProjectFile {
  id: string; path: string; region_id: string; language: string;
  analysis: {status: string; parser?: string};
}
export interface SemanticArea {
  id: string; name: string; responsibility: string; region_ids: string[];
  source_paths: string[]; risks?: Array<{description: string; source_paths: string[]}>; evidence: string; runtime_verified: boolean;
}
export interface ProjectMap {
  schema: string; root: string; generated_at: number; status: string;
  physical: {regions: Region[]; files: ProjectFile[]};
  semantic: {model_understanding: string; evidence: string; runtime_verified: boolean;
    analysis?: {status:string; runtime_runs?: Array<{tier:string;task_id:string;run_id:string|null;runtime:string;status:string;output_status?:string;requested_model?:string|null;served_model?:unknown;cache_reused?:boolean}>; errors?:Array<{tier:string;status:string;error?:unknown}>};
    areas?: SemanticArea[];
    inferred_dependencies?: Array<{source_region_id: string; target_region_id: string; reason: string; source_paths: string[]}>;
  };
  operational: {runtime_status: string; commands_executed: boolean};
  incremental?: {added: string[]; changed: string[]; deleted: string[]; unobserved: string[]};
}

export function semanticRegions(map: ProjectMap): Region[] {
  const areas = map.semantic.areas ?? [];
  const owner = new Map(areas.flatMap(area => area.region_ids.map(id => [id, area.id] as const)));
  return areas.map(area => {
    const physical = map.physical.regions.filter(region => area.region_ids.includes(region.id));
    const dependencies = (map.semantic.inferred_dependencies ?? [])
      .filter(edge => owner.get(edge.source_region_id) === area.id)
      .map(edge => owner.get(edge.target_region_id))
      .filter((id): id is string => !!id && id !== area.id);
    return {id: area.id, path: area.name, responsibility: area.responsibility,
      understanding: 'model_inferred',
      file_ids: [...new Set(physical.flatMap(region => region.file_ids))],
      dependencies: [...new Set(dependencies)],
      entries: physical.flatMap(region => region.entries), tests: physical.flatMap(region => region.tests),
      risk_assessment: area.risks?.length ? `模型推断，未验证：${area.risks.map(risk => risk.description).join('；')}` : 'unknown'};
  });
}

const labels: Record<string, string> = {
  queued: '排队', pending: '待执行', running: '运行中', succeeded: '已完成', awaiting_acceptance: '等待目标验收',
  failed: '失败', blocked: '受阻', cancelled: '已取消', active: '活跃',
  idle: '空闲', archived: '已归档', recycled: '已回收', temporary: '临时', ephemeral: '临时', persistent: '持久',
  external: '外部', unknown: '未知', thinking: '推理中', executing: '执行中',
  monitoring: '监控中', waiting: '等待', needs_input: '需要输入', completed: '已结束',
  complete: '完整', partial: '部分', analyzed: '已分析',
};
export function statusLabel(value?: string): string {
  if (!value) return '未知';
  return labels[value.toLowerCase()] ?? value;
}
export function statusTone(value?: string): string {
  const normalized = value?.toLowerCase();
  if (['failed', 'error'].includes(normalized ?? '')) return 'error';
  if (['blocked', 'waiting', 'needs_input', 'awaiting_acceptance'].includes(normalized ?? '')) return 'waiting';
  if (['succeeded', 'active'].includes(normalized ?? '')) return 'good';
  return 'neutral';
}
export function collection<T>(value: unknown, key: string): T[] {
  if (Array.isArray(value)) return value as T[];
  if (value && typeof value === 'object' && key in value) {
    const found = (value as Record<string, unknown>)[key];
    if (Array.isArray(found)) return found as T[];
  }
  throw new Error(`服务响应缺少 ${key} 列表；请检查前后端版本`);
}
export function mergeEvents(existing: ActivityEvent[], incoming: ActivityEvent[],
                            workspaceId: string, taskId?: string): ActivityEvent[] {
  const permitted = [...existing, ...incoming].filter(event =>
    event.workspace_id === workspaceId && (taskId ? event.task_id === taskId : !event.task_id));
  return [...new Map(permitted.map(event => [event.seq, event])).values()]
    .sort((a, b) => a.seq - b.seq).slice(-500);
}
export function reportedCost(events: ActivityEvent[]): number | null {
  // 只消费明确的每次 Run 累计费用；不猜测 token 单价或把未知费用填成零。
  const totals = new Map<string, number>();
  for (const event of [...events].sort((a, b) => a.seq - b.seq)) {
    const value = event.payload?.total_cost_usd;
    if (event.kind === 'usage.updated' && event.run_id && typeof value === 'number'
        && Number.isFinite(value) && value >= 0) totals.set(event.run_id, value);
  }
  return totals.size ? [...totals.values()].reduce((sum, value) => sum + value, 0) : null;
}
export function formatTime(timestamp?: number): string {
  if (!timestamp || !Number.isFinite(timestamp)) return '时间未知';
  return new Date(timestamp * 1000).toLocaleString('zh-CN', { hour12: false });
}
export function eventText(event: ActivityEvent): string {
  const payload = event.payload ?? {};
  if (typeof payload.text === 'string') return payload.text;
  if (typeof payload.message === 'string') return payload.message;
  return Object.keys(payload).length ? JSON.stringify(payload) : event.kind;
}
