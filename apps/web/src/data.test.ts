import test from 'node:test';
import assert from 'node:assert/strict';
import { collection, formatTime, mergeEvents, reportedCost, statusLabel, statusTone } from './data.ts';
import type { ActivityEvent } from './data.ts';

function event(seq:number,taskId:string|null,runId='run-a',payload:Record<string,unknown>={}): ActivityEvent {
  return {seq,task_id:taskId,run_id:runId,workspace_id:'workspace-a',kind:'usage.updated',created_at:1,payload};
}
test('未知状态不被归类为运行或成功',()=>{
  assert.equal(statusLabel(), '未知');
  assert.equal(statusLabel('vendor_unspecified'), 'vendor_unspecified');
  assert.equal(statusTone('vendor_unspecified'),'neutral');
});
test('工作空间活动不包含任务片私有事件',()=>{
  const rows=mergeEvents([],[event(1,null),event(2,'task-a'),event(3,'task-b')],'workspace-a');
  assert.deepEqual(rows.map(row=>row.seq),[1]);
});
test('任务事件同时按工作空间与任务过滤，并按序去重',()=>{
  const foreign={...event(5,'task-a'),workspace_id:'workspace-b'};
  const rows=mergeEvents([event(3,'task-a')],[event(2,'task-a'),event(3,'task-a'),event(4,'task-b'),foreign],'workspace-a','task-a');
  assert.deepEqual(rows.map(row=>row.seq),[2,3]);
});
test('缺少费用保持未知，零费用必须来自明确报告',()=>{
  assert.equal(reportedCost([event(1,'task-a')]),null);
  assert.equal(reportedCost([event(1,'task-a','run-a',{cost_usd:2})]),null);
  assert.equal(reportedCost([event(1,'task-a','run-a',{total_cost_usd:0})]),0);
});
test('每个Run仅使用最新累计费用，不重复累计流事件',()=>{
  assert.equal(reportedCost([event(1,'task-a','run-a',{total_cost_usd:1}),event(2,'task-a','run-a',{total_cost_usd:2}),event(3,'task-a','run-b',{total_cost_usd:3})]),5);
});
test('畸形响应明确失败，不伪装为空列表',()=>{
  assert.throws(()=>collection({unexpected:[]},'tasks'),/缺少 tasks/);
  assert.deepEqual(collection({tasks:[{id:'one'}]},'tasks'),[{id:'one'}]);
});

test('共享时间格式保留本地日期和时分秒，缺失或越界不显示为真实时间',()=>{
  const local = new Date(2026, 0, 2, 9, 3, 4);
  assert.equal(formatTime(local.getTime()/1000),local.toLocaleString('zh-CN',{hour12:false}));
  for(const missing of [undefined, 0, NaN, Infinity, 1e100]) assert.equal(formatTime(missing),'时间未知');
});
