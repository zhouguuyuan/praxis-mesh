// 合成 HTTP 只验证恢复入口的请求目标与确认边界；真实 API 语义由 tests/test_run_recover_api.py 覆盖。
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

type FixtureRun = {id:string;task_id:string;runtime:string;status:string;session_id?:string;process_exit_code?:number|null;result?:Record<string,unknown>;created_at:number};

async function fixture(page:Page, status:string, runs:FixtureRun[]) {
  const state={status,runs,launches:[] as unknown[],recovers:[] as unknown[],recoverFail:false};
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    const method=route.request().method();
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:[{id:'ws',root:'/fixture/recovery',kind:'persistent',status:'active',touched_at:1}]};
    else if(url.pathname==='/api/tasks')body={tasks:[{id:'task-r',workspace_id:'ws',slice_id:'s',goal:'恢复测试任务',status:state.status,acceptance:['单独核验'],created_at:1}]};
    else if(url.pathname==='/api/runtimes')body={runtimes:[
      {id:'resumable',available:true,capabilities:{resume:true}},
      {id:'no-resume',available:true,capabilities:{resume:false}},
    ]};
    else if(url.pathname==='/api/tasks/task-r/runs'&&method==='POST') {
      expect(route.request().headers()['idempotency-key']).toMatch(/^[a-f0-9-]{36}$/);
      state.launches.push(route.request().postDataJSON());
      state.status='running';
      state.runs=[...state.runs,{id:'run-new',task_id:'task-r',runtime:'resumable',status:'running',created_at:3}];
      body=state.runs.at(-1);
    } else if(url.pathname==='/api/tasks/task-r/runs')body={runs:state.runs};
    else if(url.pathname.endsWith('/recover')) {
      state.recovers.push({path:url.pathname,body:route.request().postDataJSON()});
      if(state.recoverFail)return route.fulfill({status:400,json:{detail:'原运行仍在本服务中，或尚未确认原宿主已停止'}});
      state.status='unknown';
      state.runs=state.runs.map(run=>run.id==='run-orphan'?{...run,status:'unknown'}:run);
      body=state.runs[0];
    } else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws&task=task-r');
  await expect(page.locator('.run-panel')).toContainText('恢复测试任务');
  return state;
}

test('失败任务只能从带Session且支持恢复的Run显式恢复，取消确认不发请求',async({page})=>{
  const state=await fixture(page,'failed',[
    {id:'run-a',task_id:'task-r',runtime:'resumable',status:'failed',session_id:'sess-a',process_exit_code:1,created_at:1},
    {id:'run-b',task_id:'task-r',runtime:'no-resume',status:'failed',session_id:'sess-b',created_at:2},
    {id:'run-c',task_id:'task-r',runtime:'resumable',status:'failed',created_at:2},
  ]);
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  await expect(page.locator('.run-panel')).toContainText('只能从带 Session 的执行记录显式恢复');
  const resume=page.getByRole('button',{name:'恢复此 Session',exact:true});
  await expect(resume).toHaveCount(1);
  await expect(page.locator('.run-row').filter({hasText:'run-a'})).toContainText('恢复此 Session');
  await expect(page.locator('.run-row').filter({hasText:'run-b'})).toContainText('no-resume 未声明 Session 恢复能力');
  page.once('dialog',dialog=>{expect(dialog.message()).toContain('可能消耗额度');void dialog.dismiss();});
  await resume.click();
  expect(state.launches).toEqual([]);
  page.once('dialog',dialog=>void dialog.accept());
  await resume.click();
  await expect.poll(()=>state.launches.length).toBe(1);
  expect(state.launches[0]).toEqual({runtime:'resumable',terminal:false,session_id:'sess-a',resume_from_run_id:'run-a'});
  await expect(page.locator('.run-row').filter({hasText:'run-new'})).toBeVisible();
  await expect(page.getByRole('button',{name:'恢复此 Session',exact:true})).toHaveCount(0);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});

test('已验收任务不提供恢复入口',async({page})=>{
  await fixture(page,'succeeded',[{id:'run-a',task_id:'task-r',runtime:'resumable',status:'succeeded',session_id:'sess-a',created_at:1}]);
  await expect(page.locator('.run-row')).toContainText('run-a');
  await expect(page.getByRole('button',{name:'恢复此 Session',exact:true})).toHaveCount(0);
});

test('孤儿Run需确认原宿主已停止，服务拒绝时保留错误，成功后只标为未知',async({page})=>{
  const state=await fixture(page,'running',[{id:'run-orphan',task_id:'task-r',runtime:'resumable',status:'running',created_at:1}]);
  const mark=page.getByRole('button',{name:'原宿主已停止，标为未知',exact:true});
  page.once('dialog',dialog=>{expect(dialog.message()).toContain('不会结束原生进程');void dialog.dismiss();});
  await mark.click();
  expect(state.recovers).toEqual([]);
  state.recoverFail=true;
  page.once('dialog',dialog=>void dialog.accept());
  await mark.click();
  await expect(page.locator('.run-panel').getByRole('alert')).toContainText('原运行仍在本服务中');
  await expect(page.locator('.run-row')).toContainText('运行中');
  state.recoverFail=false;
  page.once('dialog',dialog=>void dialog.accept());
  await mark.click();
  await expect(page.locator('.run-row')).toContainText('未知');
  await expect(mark).toHaveCount(0);
  expect(state.recovers).toEqual([
    {path:'/api/tasks/task-r/runs/run-orphan/recover',body:{owner_stopped:true}},
    {path:'/api/tasks/task-r/runs/run-orphan/recover',body:{owner_stopped:true}},
  ]);
  expect(state.launches).toEqual([]);
});
