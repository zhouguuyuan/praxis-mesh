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
      risk_assessment: area.risks?.length ? `Model-inferred, unverified: ${area.risks.map(risk => risk.description).join('; ')}` : 'unknown'};
  });
}

const labels: Record<string, string> = {
  queued: 'Queued', pending: 'Pending execution', running: 'Running', succeeded: 'Completed', awaiting_acceptance: 'Awaiting goal acceptance',
  failed: 'Failed', blocked: 'Blocked', cancelled: 'Cancelled', active: 'Active',
  idle: 'Idle', archived: 'Archived', recycled: 'Reclaimed', temporary: 'Temporary', ephemeral: 'Temporary', persistent: 'Persistent',
  external: 'External', unknown: 'Unknown', thinking: 'Reasoning', executing: 'Running',
  monitoring: 'Monitoring', waiting: 'Waiting', needs_input: 'Input required', completed: 'Ended',
  complete: 'Complete', partial: 'Partially complete', analyzed: 'Analyzed', done: 'Accepted',
  available: 'Available', unavailable: 'Not ready', error: 'Error', interrupted: 'Interrupted',
  observed: 'Identified', unsupported: 'File indexed', model_inferred: 'AI analysis',
  metadata_only: 'Indexed file inventory', file_too_large: 'File too large to parse', budget_exhausted: 'Scan limit reached',
  changed_during_scan: 'File changed during scan', parse_error: 'Parse failed', binary: 'Binary file',
};
export function statusLabel(value?: string): string {
  if (!value) return 'Unknown';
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
  throw new Error(`Service response lacks ${key} list; check frontend and backend versions`);
}
export function mergeEvents(existing: ActivityEvent[], incoming: ActivityEvent[],
                            workspaceId: string, taskId?: string): ActivityEvent[] {
  const permitted = [...existing, ...incoming].filter(event =>
    event.workspace_id === workspaceId && (taskId ? event.task_id === taskId : !event.task_id));
  return [...new Map(permitted.map(event => [event.seq, event])).values()]
    .sort((a, b) => a.seq - b.seq).slice(-500);
}
export function reportedCost(events: ActivityEvent[]): number | null {
  // Consume only explicit per-Run cumulative cost; never guess token prices or fill unknown cost with zero.
  const totals = new Map<string, number>();
  for (const event of [...events].sort((a, b) => a.seq - b.seq)) {
    const value = event.payload?.total_cost_usd;
    if (event.kind === 'usage.updated' && event.run_id && typeof value === 'number'
        && Number.isFinite(value) && value >= 0) totals.set(event.run_id, value);
  }
  return totals.size ? [...totals.values()].reduce((sum, value) => sum + value, 0) : null;
}
export function formatTime(timestamp?: number): string {
  if (!timestamp || !Number.isFinite(timestamp)) return 'Time unknown';
  return new Date(timestamp * 1000).toLocaleString('en-US', { hour12: false });
}
export function eventText(event: ActivityEvent): string {
  const payload = event.payload ?? {};
  if (typeof payload.text === 'string') return payload.text;
  if (typeof payload.message === 'string') return payload.message;
  if (event.kind === 'project_map.updated') {
    const changes = payload.incremental as {added?:unknown[];changed?:unknown[];deleted?:unknown[]}|undefined;
    return `Project structure updated${payload.status==='partial'?' (some files have not been scanned)':''}: added ${changes?.added?.length??0}, changed ${changes?.changed?.length??0}, removed ${changes?.deleted?.length??0}. `;
  }
  if (event.kind === 'workspace.attached') return 'Project connected to the local workbench.';
  if (event.kind.startsWith('task.')) return typeof payload.goal==='string'?payload.goal:'Task record updated.';
  if (event.kind.startsWith('run.')) return typeof payload.status==='string'?`Execution status: ${statusLabel(payload.status)}`:'Run record updated.';
  return Object.keys(payload).length ? 'Record updated; expand to view raw data.' : 'Recorded.';
}

export function eventLabel(kind:string):string {
  if(kind==='project_map.updated')return 'Project scan';
  if(kind.startsWith('workspace.'))return 'Project';
  if(kind.startsWith('task.'))return 'Tasks';
  if(kind.startsWith('run.'))return 'Execution';
  if(kind.startsWith('memory.'))return 'Memory';
  if(kind.startsWith('organization.'))return 'Collaboration';
  return 'Activity';
}
