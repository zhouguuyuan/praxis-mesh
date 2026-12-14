// Synthetic HTTP verifies only the recovery request target and confirmation boundary; real API semantics are covered by tests/test_run_recover_api.py.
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
    else if(url.pathname==='/api/tasks')body={tasks:[{id:'task-r',workspace_id:'ws',slice_id:'s',goal:'Recovery test task',status:state.status,acceptance:['Verify independently'],created_at:1}]};
    else if(url.pathname==='/api/runtimes')body={runtimes:[
      {id:'resumable',available:true,capabilities:{resume:true}},
      {id:'no-resume',available:true,capabilities:{resume:false}},
    ]};
    else if(url.pathname==='/api/tasks/task-r/runs'&&method==='POST') {
      state.launches.push(route.request().postDataJSON());
      state.status='running';
      state.runs=[...state.runs,{id:'run-new',task_id:'task-r',runtime:'resumable',status:'running',created_at:3}];
      body=state.runs.at(-1);
    } else if(url.pathname==='/api/tasks/task-r/runs')body={runs:state.runs};
    else if(url.pathname.endsWith('/recover')) {
      state.recovers.push({path:url.pathname,body:route.request().postDataJSON()});
      if(state.recoverFail)return route.fulfill({status:400,json:{detail:'The original run is still on this service, or its original host has not been confirmed stopped'}});
      state.status='unknown';
      state.runs=state.runs.map(run=>run.id==='run-orphan'?{...run,status:'unknown'}:run);
      body=state.runs[0];
    } else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws&task=task-r');
  await expect(page.locator('.run-panel')).toContainText('Recovery test task');
  return state;
}

test('failed tasks resume only explicitly from a Run with a resumable Session; cancelling the confirmation sends no request',async({page})=>{
  const state=await fixture(page,'failed',[
    {id:'run-a',task_id:'task-r',runtime:'resumable',status:'failed',session_id:'sess-a',process_exit_code:1,created_at:1},
    {id:'run-b',task_id:'task-r',runtime:'no-resume',status:'failed',session_id:'sess-b',created_at:2},
    {id:'run-c',task_id:'task-r',runtime:'resumable',status:'failed',created_at:2},
  ]);
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await expect(page.locator('.run-panel')).toContainText('can only be resumed explicitly from a run record with a Session');
  const resume=page.getByRole('button',{name:'Resume this Session',exact:true});
  await expect(resume).toHaveCount(1);
  await expect(page.locator('.run-row').filter({hasText:'run-a'})).toContainText('Resume this Session');
  await expect(page.locator('.run-row').filter({hasText:'run-b'})).toContainText('no-resume has not declared Session resume support');
  page.once('dialog',dialog=>{expect(dialog.message()).toContain('may use quota');void dialog.dismiss();});
  await resume.click();
  expect(state.launches).toEqual([]);
  page.once('dialog',dialog=>void dialog.accept());
  await resume.click();
  await expect.poll(()=>state.launches.length).toBe(1);
  expect(state.launches[0]).toEqual({runtime:'resumable',terminal:false,session_id:'sess-a'});
  await expect(page.locator('.run-row').filter({hasText:'run-new'})).toBeVisible();
  await expect(page.getByRole('button',{name:'Resume this Session',exact:true})).toHaveCount(0);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});

test('accepted tasks have no resume action',async({page})=>{
  await fixture(page,'succeeded',[{id:'run-a',task_id:'task-r',runtime:'resumable',status:'succeeded',session_id:'sess-a',created_at:1}]);
  await expect(page.locator('.run-row')).toContainText('run-a');
  await expect(page.getByRole('button',{name:'Resume this Session',exact:true})).toHaveCount(0);
});

test('an orphaned Run requires confirming the original host stopped; server rejections keep the error and success only marks it unknown',async({page})=>{
  const state=await fixture(page,'running',[{id:'run-orphan',task_id:'task-r',runtime:'resumable',status:'running',created_at:1}]);
  const mark=page.getByRole('button',{name:'Original host stopped; mark unknown',exact:true});
  page.once('dialog',dialog=>{expect(dialog.message()).toContain('does not end the native process');void dialog.dismiss();});
  await mark.click();
  expect(state.recovers).toEqual([]);
  state.recoverFail=true;
  page.once('dialog',dialog=>void dialog.accept());
  await mark.click();
  await expect(page.locator('.run-panel').getByRole('alert')).toContainText('The original run is still on this service');
  await expect(page.locator('.run-row')).toContainText('Running');
  state.recoverFail=false;
  page.once('dialog',dialog=>void dialog.accept());
  await mark.click();
  await expect(page.locator('.run-row')).toContainText('Unknown');
  await expect(mark).toHaveCount(0);
  expect(state.recovers).toEqual([
    {path:'/api/tasks/task-r/runs/run-orphan/recover',body:{owner_stopped:true}},
    {path:'/api/tasks/task-r/runs/run-orphan/recover',body:{owner_stopped:true}},
  ]);
  expect(state.launches).toEqual([]);
});
