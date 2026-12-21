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
  structure_summary?: string; evidence_paths?: string[];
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
  overview?: {file_count:number;region_count:number;languages:string[];entrypoints:Array<{kind:string;command?:string;path?:string;source?:string}>;test_commands:Array<{command:string;source:string}>;test_file_count:number};
  discovery?: {source:string;policy_revision?:number;inventory_complete?:boolean;excluded:Array<{path:string;reason:string}>;truncated:boolean};
  counts?: {bytes_read:number;parsed_files:number;excluded:number;git_ignored?:number};
  diagnostics?: Array<{kind:string;path:string}>;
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
  queued: '排队', ready: '就绪', pending: '待执行', running: '运行中', succeeded: '已完成', awaiting_acceptance: '等待目标验收',
  failed: '失败', blocked: '受阻', cancelled: '已取消', active: '活跃',
  idle: '空闲', archived: '已归档', recycled: '已回收', temporary: '临时', ephemeral: '临时', persistent: '持久',
  external: '外部', unknown: '未知', thinking: '推理中', executing: '执行中',
  monitoring: '监控中', waiting: '等待', needs_input: '需要输入', completed: '已结束',
  complete: '完整', partial: '部分完成', analyzed: '已分析', done: '已验收',
  available: '可使用', unavailable: '未就绪', error: '出错', interrupted: '已中断',
  observed: '已识别', unsupported: '文件已收录', model_inferred: 'AI 分析',
  metadata_only: '已收录文件清单', file_too_large: '文件过大，未解析', budget_exhausted: '达到扫描上限',
  changed_during_scan: '扫描时文件有变化', parse_error: '解析失败', binary: '二进制文件',
};
// 仅用于呈现。协议、用户输入、日志和历史收据保留原值。
export function runtimeLabel(id:string):string {
  switch (id) {
    case 'orchestra': return '模型调度';
    case 'machinepilot': return '本机算力';
    default: return id;
  }
}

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
const localTime = new Intl.DateTimeFormat('zh-CN', {
  year:'numeric', month:'numeric', day:'numeric', hour:'numeric', minute:'numeric', second:'numeric', hour12:false,
});
export function formatTime(timestamp?: number): string {
  if (!timestamp || !Number.isFinite(timestamp)) return '时间未知';
  const date = new Date(timestamp * 1000);
  return Number.isNaN(date.getTime()) ? '时间未知' : localTime.format(date);
}
export function eventText(event: ActivityEvent): string {
  const payload = event.payload ?? {};
  if (typeof payload.text === 'string') return payload.text;
  if (typeof payload.message === 'string') return payload.message;
  if (event.kind === 'project_map.updated') {
    const changes = payload.incremental as {added?:unknown[];changed?:unknown[];deleted?:unknown[]}|undefined;
    return `项目结构已更新${payload.status==='partial'?'（部分文件尚未扫描）':''}：新增 ${changes?.added?.length??0}，变化 ${changes?.changed?.length??0}，移除 ${changes?.deleted?.length??0}。`;
  }
  if (event.kind === 'workspace.attached') return '项目已接入本机工作台。';
  if (event.kind.startsWith('task.')) return typeof payload.goal==='string'?payload.goal:'任务记录已更新。';
  if (event.kind.startsWith('run.')) return typeof payload.status==='string'?`执行状态：${statusLabel(payload.status)}`:'执行记录已更新。';
  return Object.keys(payload).length ? '记录已更新，展开查看原始数据。' : '已记录。';
}

export function eventLabel(kind:string):string {
  if(kind==='project_map.updated')return '项目识别';
  if(kind.startsWith('workspace.'))return '项目';
  if(kind.startsWith('task.'))return '任务';
  if(kind.startsWith('run.'))return '执行';
  if(kind.startsWith('memory.'))return '记忆';
  if(kind.startsWith('organization.'))return '协作';
  return '活动';
}
