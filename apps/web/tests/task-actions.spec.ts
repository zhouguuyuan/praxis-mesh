// Synthetic HTTP verifies only operation targets and frontend state; it does not start or accept real models.
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

function deferred() {
  let release=()=>{};
  const promise=new Promise<void>(resolve=>{release=resolve;});
  return {promise,release};
}
async function fixture(page:Page, status='pending') {
  const tasks=[{id:'task-a',workspace_id:'ws-a',slice_id:'slice-a',goal:'Goal A',status,acceptance:['Relevant regressions pass'],created_at:1},
    {id:'task-b',workspace_id:'ws-b',slice_id:'slice-b',goal:'Goal B',status,acceptance:['Relevant regressions pass'],created_at:2}];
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
  await expect(page.locator('.run-panel')).toContainText('Goal A');
  return state;
}
async function selectTask(page:Page, name:'a'|'b') {
  await page.getByLabel('Select workspace').selectOption(`ws-${name}`);
  await page.locator('.task-row').click();
  await expect(page.locator('.run-panel')).toContainText(`Goal ${name.toUpperCase()}`);
}

test('this run’s model and timeout are submitted with the Run; switching tasks clears the selection and invalid values do not start',async({page},testInfo)=>{
  await fixture(page);
  const bodies:unknown[]=[];
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({json:{id:'run-a',runtime:'fixture-runtime',status:'running'}});
  });
  await page.getByLabel('Select Runtime').selectOption('fixture-runtime');
  const model=page.getByLabel('Model or alias (optional)');
  const timeout=page.getByLabel('Timeout for this run (seconds, optional)');
  await model.fill('task-model');await timeout.fill('17.5');
  await selectTask(page,'b');
  await expect(model).toHaveValue('');await expect(timeout).toHaveValue('');
  await selectTask(page,'a');
  await model.fill('-not-a-model');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await model.fill('task-model');await timeout.fill('0');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await timeout.fill('86401');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  expect(bodies).toEqual([]);
  await timeout.fill('17.5');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.locator('.run-panel').screenshot({path:testInfo.outputPath('run-options-phone.png')});
  await page.getByRole('button',{name:'Start execution',exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  expect(bodies[0]).toEqual({runtime:'fixture-runtime',terminal:false,model:'task-model',timeout:17.5});
});

test('Orchestraonly executable target IDs can be selected; targets withdrawn after refresh cannot start',async({page},testInfo)=>{
  await fixture(page);
  let available=true;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>route.fulfill({json:{source:'running',executed:false,targets:[
    {id:'local-target',model:'different-model-name',channel:'gateway',task_supported:true,available,reason:available?null:'Local executable unavailable'},
    {id:'super-only',model:'codex-model',channel:'codex-native',task_supported:false,available:false,reason:'Super sessions only'},
  ]}}));
  const bodies:unknown[]=[];
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({json:{id:'run-a',runtime:'orchestra',status:'running'}});
  });
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select Runtime').selectOption('orchestra');
  const target=page.getByLabel('Execution target',{exact:true});
  await expect(target.locator('option[value="super-only"]')).toBeDisabled();
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await target.selectOption('local-target');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeEnabled();
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect((await target.boundingBox())?.width??0).toBeGreaterThan(300);
  await page.locator('.run-panel').screenshot({path:testInfo.outputPath('orchestra-targets-phone.png')});
  available=false;
  await page.getByRole('button',{name:'Refresh execution targets',exact:true}).click();
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  expect(bodies).toEqual([]);
  available=true;
  await page.getByRole('button',{name:'Refresh execution targets',exact:true}).click();
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeEnabled();
  await page.getByRole('button',{name:'Start execution',exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  expect(bodies[0]).toEqual({runtime:'orchestra',terminal:false,model:'local-target'});
});

test('Orchestracatalog read failures do not switch to other services or select or retry tasks automatically',async({page})=>{
  await fixture(page);
  let reads=0;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>{
    reads++;return route.fulfill({status:503,json:{detail:'Plugin-owned service unreachable'}});
  });
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select Runtime').selectOption('orchestra');
  await expect(page.locator('.run-panel').getByRole('alert')).toContainText('Plugin-owned service unreachable');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  expect(reads).toBe(1);
  await page.getByRole('button',{name:'Refresh execution targets',exact:true}).click();
  await expect.poll(()=>reads).toBe(2);
});

test('after switching tasks the original execution request remains tracked and refreshes only its run records',async({page})=>{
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
    await page.getByLabel('Select Runtime').selectOption('fixture-runtime');
    await page.getByRole('button',{name:'Start execution',exact:true}).click();
    await expect(page.getByRole('button',{name:'Processing execution request…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeEnabled();
    await selectTask(page,'a');
    await expect(page.getByRole('button',{name:'Processing execution request…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    const done=page.waitForResponse(response=>response.url().endsWith('/api/tasks/task-a/runs')&&response.request().method()==='POST');
    pending.release();await done;
    await selectTask(page,'a');
    await expect(page.locator('.run-row')).toContainText('run-a');
    await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
    await expect(page.locator('.run-panel')).toContainText('This task already has an active run');
    expect(posts).toBe(1);
  } finally {pending.release();}
});

test('cancellation errors stay with the original task and remain visible on return',async({page})=>{
  const state=await fixture(page,'running');
  state.runsA=[{id:'run-a',runtime:'fixture-runtime',status:'running'}];
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  const pending=deferred();
  await page.route('**/api/runs/run-a/cancel',async route=>{
    await pending.promise;
    await route.fulfill({status:409,json:{detail:'Test: Runtime did not confirm cancellation'}});
  });
  try {
    await page.getByRole('button',{name:'Cancel',exact:true}).click();
    await expect(page.getByRole('button',{name:'Requesting cancellation…',exact:true})).toBeDisabled();
    await selectTask(page,'b');
    const done=page.waitForResponse(response=>response.url().endsWith('/api/runs/run-a/cancel'));
    pending.release();await done;
    await expect(page.locator('.run-panel').getByRole('alert')).toHaveCount(0);
    await selectTask(page,'a');
    await expect(page.locator('.run-panel').getByRole('alert')).toContainText('Runtime did not confirm cancellation');
    await expect(page.locator('.run-row')).toContainText('Running');
  } finally {pending.release();}
});

test('acceptance response for original task does not clear new evidence for current task',async({page})=>{
  const state=await fixture(page,'awaiting_acceptance');
  // Uses the same workspace so the real list refresh after acceptance becomes an observable completion signal.
  state.tasks[1].workspace_id='ws-a';
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  const pending=deferred();
  let submitted:unknown;
  await page.route('**/api/tasks/task-a/complete',async route=>{
    submitted=route.request().postDataJSON();
    await pending.promise;
    state.tasks[0].status='succeeded';
    await route.fulfill({json:state.tasks[0]});
  });
  try {
    await page.getByRole('textbox',{name:'Relevant regressions pass',exact:true}).fill('Measured evidence for A');
    await page.getByRole('button',{name:'Submit acceptance claim',exact:true}).click();
    await expect(page.getByRole('button',{name:'Submitting…',exact:true})).toBeDisabled();
    await page.locator('.task-row').filter({hasText:'Goal B'}).click();
    await page.getByRole('textbox',{name:'Relevant regressions pass',exact:true}).fill('Unsubmitted evidence for B');
    const refreshed=page.waitForResponse(response=>new URL(response.url()).pathname==='/api/tasks');
    pending.release();await refreshed;
    await expect(page.getByRole('textbox',{name:'Relevant regressions pass',exact:true})).toHaveValue('Unsubmitted evidence for B');
    expect(submitted).toEqual({evidence:{'Relevant regressions pass':'Measured evidence for A'}});
  } finally {pending.release();}
});


test('Orchestragateway-free native mode switch, omitted model, 1..3600 second timeout and exactPOST',async({page})=>{
  await fixture(page);
  let nativeReads=0;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{native_tasks:true}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>route.fulfill({json:{source:'running',executed:false,targets:[
    {id:'local-target',model:'different-model-name',channel:'gateway',task_supported:true,available:true,reason:null},
  ]}}));
  await page.route('**/api/plugins/orchestra/native-channels',route=>{
    nativeReads++;
    return route.fulfill({json:{
      schema:'orchestra.execution-targets.v1',
      source:'unconfigured',
      executed:false,
      availability_scope:'local_prerequisites_only',
      channels:[
        {id:'claude-native',task_supported:true,available:true,reason:null,authentication_verified:false,generation_verified:false,served_model:null,selected_account:null},
        {id:'claude-official',task_supported:true,available:false,reason:'claude CLI not found',authentication_verified:false,generation_verified:false,served_model:null,selected_account:null},
      ],
    }});
  });
  const bodies:unknown[]=[];
  await page.route('**/api/tasks/task-a/runs',async route=>{
    if(route.request().method()!=='POST')return route.fallback();
    bodies.push(route.request().postDataJSON());
    return route.fulfill({json:{id:'run-a',runtime:'orchestra',status:'running'}});
  });
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select Runtime').selectOption('orchestra');
  expect(nativeReads).toBe(0);
  await page.getByLabel('Execution target',{exact:true}).selectOption('local-target');
  const mode=page.getByLabel('Execution mode',{exact:true});
  await mode.selectOption('native');
  await expect.poll(()=>nativeReads).toBe(1);
  const channel=page.getByLabel('Native channel',{exact:true});
  await expect(channel.locator('option[value="claude-official"]')).toBeDisabled();
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await channel.selectOption('claude-native');
  const model=page.getByLabel('Native model (optional)',{exact:true});
  await expect(model).toHaveValue('');
  await model.fill('sonnet');
  await mode.selectOption('managed');
  await mode.selectOption('native');
  await expect(model).toHaveValue('');
  await channel.selectOption('claude-native');
  const timeout=page.getByLabel('Timeout for this run (seconds, optional)');
  await timeout.fill('0');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await timeout.fill('3601');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
  await timeout.fill('60');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeEnabled();
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect((await channel.boundingBox())?.width??0).toBeGreaterThan(300);
  await page.getByRole('button',{name:'Start execution',exact:true}).click();
  await expect.poll(()=>bodies.length).toBe(1);
  expect(bodies[0]).toEqual({runtime:'orchestra',terminal:false,execution_mode:'native',channel:'claude-native',timeout:60});
});

test('older Orchestra without native_tasks prompts an upgrade and does not advertise native availability',async({page})=>{
  await fixture(page);
  let nativeReads=0;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>route.fulfill({json:{source:'running',executed:false,targets:[]}}));
  await page.route('**/api/plugins/orchestra/native-channels',route=>{
    nativeReads++;
    return route.fulfill({json:{}});
  });
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select Runtime').selectOption('orchestra');
  const mode=page.getByLabel('Execution mode',{exact:true});
  await expect(mode.locator('option[value="native"]')).toHaveCount(0);
  await expect(page.locator('.run-panel')).toContainText('upgrade Orchestra on the Extensions page first');
  expect(nativeReads).toBe(0);
});

test('withdrawn native capability never silently switches to managed mode',async({page})=>{
  await fixture(page);
  let supported=true;
  await page.route('**/api/runtimes',route=>route.fulfill({json:{runtimes:[{id:'orchestra',available:true,capabilities:{native_tasks:supported}}]}}));
  await page.route('**/api/plugins/orchestra/execution-targets',route=>route.fulfill({json:{source:'running',executed:false,targets:[]}}));
  await page.route('**/api/plugins/orchestra/native-channels',route=>route.fulfill({json:{channels:[{id:'claude-native',task_supported:true,available:true,reason:null}]}}));
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select Runtime').selectOption('orchestra');
  await page.getByLabel('Execution mode',{exact:true}).selectOption('native');
  await page.getByLabel('Native channel',{exact:true}).selectOption('claude-native');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeEnabled();
  supported=false;
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await expect(page.getByLabel('Execution mode',{exact:true})).toHaveValue('native');
  await expect(page.locator('.run-panel')).toContainText('it will not switch to managed mode automatically');
  await expect(page.getByRole('button',{name:'Start execution',exact:true})).toBeDisabled();
});

test('the same Run can expand its execution request and receipt; unknown values stay null and mobile does not overflow',async({page})=>{
  await fixture(page);
  await page.route('**/api/tasks/task-a/runs',route=>route.fulfill({json:{runs:[{id:'run-native',runtime:'orchestra',status:'blocked',process_exit_code:1,
    result:{execution:{mode:'native',channel:'claude-native',requested_model:null},receipt:{error:{code:'permission_required'},served_model:null,selected_account:null}}}]}}));
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.setViewportSize({width:390,height:844});
  await page.getByText('View execution request and receipt',{exact:true}).click();
  const receipt=page.locator('.run-receipt pre');
  await expect(receipt).toContainText('permission_required');
  await expect(receipt).toContainText('"requested_model": null');
  await expect(receipt).toContainText('"served_model": null');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBeTruthy();
});
