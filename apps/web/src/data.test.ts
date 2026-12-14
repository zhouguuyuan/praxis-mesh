import test from 'node:test';
import assert from 'node:assert/strict';
import { collection, mergeEvents, reportedCost, statusLabel, statusTone } from './data.ts';
import type { ActivityEvent } from './data.ts';

function event(seq:number,taskId:string|null,runId='run-a',payload:Record<string,unknown>={}): ActivityEvent {
  return {seq,task_id:taskId,run_id:runId,workspace_id:'workspace-a',kind:'usage.updated',created_at:1,payload};
}
test('unknown statuses are not classified as running or successful',()=>{
  assert.equal(statusLabel(), 'Unknown');
  assert.equal(statusLabel('vendor_unspecified'), 'vendor_unspecified');
  assert.equal(statusTone('vendor_unspecified'),'neutral');
});
test('workspace activity excludes private task-slice events',()=>{
  const rows=mergeEvents([],[event(1,null),event(2,'task-a'),event(3,'task-b')],'workspace-a');
  assert.deepEqual(rows.map(row=>row.seq),[1]);
});
test('task events filter by workspace and task and deduplicate by sequence',()=>{
  const foreign={...event(5,'task-a'),workspace_id:'workspace-b'};
  const rows=mergeEvents([event(3,'task-a')],[event(2,'task-a'),event(3,'task-a'),event(4,'task-b'),foreign],'workspace-a','task-a');
  assert.deepEqual(rows.map(row=>row.seq),[2,3]);
});
test('missing cost stays unknown; zero requires an explicit report',()=>{
  assert.equal(reportedCost([event(1,'task-a')]),null);
  assert.equal(reportedCost([event(1,'task-a','run-a',{cost_usd:2})]),null);
  assert.equal(reportedCost([event(1,'task-a','run-a',{total_cost_usd:0})]),0);
});
test('each Run uses only its latest cumulative cost without recounting stream events',()=>{
  assert.equal(reportedCost([event(1,'task-a','run-a',{total_cost_usd:1}),event(2,'task-a','run-a',{total_cost_usd:2}),event(3,'task-a','run-b',{total_cost_usd:3})]),5);
});
test('malformed responses fail explicitly rather than becoming empty lists',()=>{
  assert.throws(()=>collection({unexpected:[]},'tasks'),/lacks tasks/);
  assert.deepEqual(collection({tasks:[{id:'one'}]},'tasks'),[{id:'one'}]);
});
