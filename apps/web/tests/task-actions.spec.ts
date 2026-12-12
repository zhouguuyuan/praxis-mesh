// 合成 HTTP 只验证操作目标和前端状态，不启动或验收真实模型。
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

function deferred() {
  let release=()=>{};
  const promise=new Promise<void>(resolve=>{release=resolve;});
  return {promise,release};
}
async function fixture(page:Page, status='pending') {
  const tasks=[{id:'task-a',workspace_id:'ws-a',slice_id:'slice-a',goal:'目标 A',status,acceptance:['相关回归通过'],created_at:1},
    {id:'task-b',workspace_id:'ws-b',slice_id:'slice-b',goal:'目标 B',status,acceptance:['相关回归通过'],created_at:2}];
  const state={tasks,runsA:[] as {id:string;runtime:string;status:string}[]};
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:['a','b'].map(name=>({id:`ws-${name}`,root:`/fixture/${name}`,kind:'persistent',status:'active',touched_at:1}))};
    else if(url.pathname==='/api/tasks')body={tasks:tasks.filter(task=>task.workspace_id===url.searchParams.get('workspace_id'))};
    else if(url.pathname==='/api/runtimes')body={runtimes:[{id:'fixture-runtime',available:true,capabilities:{}}]};
    else if(url.pathname.endsWith('/runs'))body={runs:url.pathname.includes('/task-a/')?state.runsA:[]};
    else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws-a&task=task-a');
  await expect(page.locator('.run-panel')).toContainText('目标 A');
  return state;
}
async function selectTask(page:Page, name:'a'|'b') {
  await page.getByLabel('选择工作空间').selectOption(`ws-${name}`);
  await page.locator('.task-row').click();
  await expect(page.locator('.run-panel')).toContainText(`目标 ${name.toUpperCase()}`);
}

test('本次模型与超时随Run提交，切换任务清空选择且非法值不启动',async({page},testInfo)=>{
  await fixture(page);
  const bodies:unknown[]=[];
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({json:{id:'run-a',runtime:'fixture-runtime',status:'running'}});
  });
  await page.getByLabel('选择 Runtime').selectOption('fixture-runtime');
  const model=page.getByLabel('模型或别名（可选）');
  const timeout=page.getByLabel('本次超时（秒，可选）');
  await model.fill('task-model');await timeout.fill('17.5');
  await selectTask(page,'b');
  await expect(model).toHaveValue('');await expect(timeout).toHaveValue('');
  await selectTask(page,'a');
  await model.fill('-not-a-model');
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  await model.fill('task-model');await timeout.fill('0');
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  await timeout.fill('86401');
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  expect(bodies).toEqual([]);
  await timeout.fill('17.5');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.locator('.run-panel').screenshot({path:testInfo.outputPath('run-options-phone.png')});
  await page.getByRole('button',{name:'开始执行',exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  expect(bodies[0]).toEqual({runtime:'fixture-runtime',terminal:false,model:'task-model',timeout:17.5});
});

test('Orchestra只选择可执行目标ID，刷新后撤回的目标不能继续启动',async({page},testInfo)=>{
  await fixture(page);
  let available=true;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>route.fulfill({json:{source:'running',executed:false,targets:[
    {id:'local-target',model:'different-model-name',channel:'gateway',task_supported:true,available,reason:available?null:'本地程序不可用'},
    {id:'super-only',model:'codex-model',channel:'codex-native',task_supported:false,available:false,reason:'仅支持Super会话'},
  ]}}));
  const bodies:unknown[]=[];
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({json:{id:'run-a',runtime:'orchestra',status:'running'}});
  });
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  await page.getByLabel('选择 Runtime').selectOption('orchestra');
  const target=page.getByLabel('执行目标',{exact:true});
  await expect(target.locator('option[value="super-only"]')).toBeDisabled();
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  await target.selectOption('local-target');
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeEnabled();
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect((await target.boundingBox())?.width??0).toBeGreaterThan(300);
  await page.locator('.run-panel').screenshot({path:testInfo.outputPath('orchestra-targets-phone.png')});
  available=false;
  await page.getByRole('button',{name:'刷新执行目标',exact:true}).click();
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  expect(bodies).toEqual([]);
  available=true;
  await page.getByRole('button',{name:'刷新执行目标',exact:true}).click();
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeEnabled();
  await page.getByRole('button',{name:'开始执行',exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  expect(bodies[0]).toEqual({runtime:'orchestra',terminal:false,model:'local-target'});
});

test('Orchestra目录读取失败不切换其他服务，不自动选择或重试任务',async({page})=>{
  await fixture(page);
  let reads=0;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>{
    reads++;return route.fulfill({status:503,json:{detail:'插件自有服务不可连接'}});
  });
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  await page.getByLabel('选择 Runtime').selectOption('orchestra');
  await expect(page.locator('.run-panel').getByRole('alert')).toContainText('插件自有服务不可连接');
  await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
  expect(reads).toBe(1);
  await page.getByRole('button',{name:'刷新执行目标',exact:true}).click();
  await expect.poll(()=>reads).toBe(2);
});

test('切换任务后仍跟踪原执行请求，并只刷新其执行记录',async({page})=>{
  const state=await fixture(page);
  const pending=deferred();
  let posts=0;
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    posts++;
    await pending.promise;
    state.tasks[0].status='running';
    state.runsA=[{id:'run-a',runtime:'fixture-runtime',status:'running'}];
    await route.fulfill({json:state.runsA[0]});
  });
  try {
    await page.getByLabel('选择 Runtime').selectOption('fixture-runtime');
    await page.getByRole('button',{name:'开始执行',exact:true}).click();
    await expect(page.getByRole('button',{name:'执行请求处理中…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeEnabled();
    await selectTask(page,'a');
    await expect(page.getByRole('button',{name:'执行请求处理中…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    const done=page.waitForResponse(response=>response.url().endsWith('/api/tasks/task-a/runs')&&response.request().method()==='POST');
    pending.release();await done;
    await selectTask(page,'a');
    await expect(page.locator('.run-row')).toContainText('run-a');
    await expect(page.getByRole('button',{name:'开始执行',exact:true})).toBeDisabled();
    await expect(page.locator('.run-panel')).toContainText('此任务已有活跃运行');
    expect(posts).toBe(1);
  } finally {pending.release();}
});

test('取消错误只保留在原任务，切回后仍可查看实际失败',async({page})=>{
  const state=await fixture(page,'running');
  state.runsA=[{id:'run-a',runtime:'fixture-runtime',status:'running'}];
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  const pending=deferred();
  await page.route('**/api/runs/run-a/cancel',async route=>{
    await pending.promise;
    await route.fulfill({status:409,json:{detail:'测试：Runtime 未确认取消'}});
  });
  try {
    await page.getByRole('button',{name:'取消',exact:true}).click();
    await expect(page.getByRole('button',{name:'取消请求中…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    const done=page.waitForResponse(response=>response.url().endsWith('/api/runs/run-a/cancel'));
    pending.release();await done;
    await expect(page.locator('.run-panel').getByRole('alert')).toHaveCount(0);
    await selectTask(page,'a');
    await expect(page.locator('.run-panel').getByRole('alert')).toContainText('Runtime 未确认取消');
    await expect(page.locator('.run-row')).toContainText('运行中');
  } finally {pending.release();}
});

test('原任务验收返回不会清空当前任务的新证据',async({page})=>{
  const state=await fixture(page,'awaiting_acceptance');
  // 使用同一工作空间，让验收后的真实列表刷新成为可观察的完成信号。
  state.tasks[1].workspace_id='ws-a';
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  const pending=deferred();
  let submitted:unknown;
  await page.route('**/api/tasks/task-a/complete',async route=>{
    submitted=route.request().postDataJSON();
    await pending.promise;
    state.tasks[0].status='succeeded';
    await route.fulfill({json:state.tasks[0]});
  });
  try {
    await page.getByRole('textbox',{name:'相关回归通过',exact:true}).fill('A 的实测证据');
    await page.getByRole('button',{name:'提交验收声明',exact:true}).click();
    await expect(page.getByRole('button',{name:'提交中…',exact:true})).toBeDisabled();
    await page.locator('.task-row').filter({hasText:'目标 B'}).click();
    await page.getByRole('textbox',{name:'相关回归通过',exact:true}).fill('B 的未提交证据');
    const refreshed=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/tasks');
    pending.release();await refreshed;
    await expect(page.getByRole('textbox',{name:'相关回归通过',exact:true})).toHaveValue('B 的未提交证据');
    expect(submitted).toEqual({evidence:{'相关回归通过':'A 的实测证据'}});
  } finally {pending.release();}
});
