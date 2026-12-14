import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const source={id:'source-task',workspace_id:'ws-a',slice_id:'old-slice',goal:'Repair original task',status:'failed',created_at:1,
  context:'Problem background\n<script>window.taskDataExecuted=true</script>',constraints:['Preserve changes\nincluding untracked files','Leave production unchanged'],acceptance:['Regression passes\ninclude command results'],owner_role_id:'original-role'};

async function fixture(page:Page) {
  const state={posts:[] as Record<string,unknown>[],tasks:[source] as Array<Record<string,unknown>>,fail:false};
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:['a','b'].map(id=>({id:`ws-${id}`,root:`/fixture/${id}`,kind:'persistent',status:'active',touched_at:1}))};
    else if(url.pathname==='/api/tasks') {
      if(route.request().method()==='POST') {
        const input=route.request().postDataJSON();state.posts.push(input);
        if(state.fail)return route.fulfill({status:422,json:{detail:'Synthetic failure: check task definition'}});
        const created={...input,id:`task-new-${state.posts.length}`,slice_id:'new-slice',status:'ready',created_at:2};
        state.tasks.push(created);return route.fulfill({status:201,json:created});
      }
      body={tasks:state.tasks.filter(task=>task.workspace_id===url.searchParams.get('workspace_id'))};
    } else if(url.pathname==='/api/runtimes')body={runtimes:[]};
    else if(url.pathname.endsWith('/runs')) {
      expect(route.request().method()).toBe('GET');
      body={runs:url.pathname.includes('source-task')?[{id:'old-run',runtime:'fixture',status:'failed',session_id:'must-not-copy',result:{receipt:{old:true}}}]:[]};
    } else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws-a&task=source-task');
  await expect(page.locator('.run-panel')).toContainText(source.goal);
  return state;
}

async function openNew(page:Page) {
  await page.getByRole('button',{name:'New task',exact:true}).click();
  return page.getByRole('dialog',{name:'Create task',exact:true});
}

test('definitions display safely; reusing multi-line items keeps them intact and creates only a separate task',async({page})=>{
  const state=await fixture(page);
  const definition=page.getByRole('region',{name:'Task definition',exact:true});
  await definition.getByText('View background, constraints and acceptance criteria',{exact:true}).click();
  await expect(definition).toContainText(source.context);
  expect(await page.evaluate(()=>Object.hasOwn(window,'taskDataExecuted'))).toBe(false);
  await definition.getByRole('button',{name:'Use as new task draft'}).click();
  const dialog=page.getByRole('dialog',{name:'Create task',exact:true});
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue(source.goal);
  await expect(dialog.getByLabel('Background (optional)')).toHaveValue(source.context);
  await expect(dialog).toContainText('Roles, dependencies, Sessions, receipts, memory and acceptance claims are not copied');
  await expect(dialog).toContainText('unedited lists stay as they are');
  expect(state.posts).toHaveLength(0);
  await dialog.getByRole('button',{name:'Create task',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts).toEqual([{workspace_id:'ws-a',goal:source.goal,context:source.context,constraints:source.constraints,acceptance:source.acceptance}]);
  await expect(page).toHaveURL(/task=task-new-1/);
  await expect(page.locator('.run-row')).toHaveCount(0);
  expect(source.status).toBe('failed');
});

test('context, per-line constraints and acceptance submit exactly; failures keep all input and retry after manual correction',async({page})=>{
  const state=await fixture(page);state.fail=true;
  const dialog=await openNew(page);
  await dialog.getByLabel('Task goal',{exact:true}).fill('  Explicit new goal  ');
  await dialog.getByLabel('Background (optional)').fill(' Original background\nsecond line ');
  await dialog.getByLabel('Constraints (one per line, optional)').fill(' Preserve files \n\n Keep permissions unchanged ');
  await dialog.getByLabel('Acceptance criteria (one per line)').fill(' Actual regression passes \n\n Manual inspection ');
  await dialog.getByRole('button',{name:'Create task',exact:true}).click();
  await expect(dialog.getByRole('alert')).toContainText('Synthetic failure');
  await expect(dialog.getByLabel('Background (optional)')).toHaveValue(' Original background\nsecond line ');
  expect(state.posts).toHaveLength(1);
  expect(state.posts[0]).toEqual({workspace_id:'ws-a',goal:'Explicit new goal',context:' Original background\nsecond line ',constraints:['Preserve files','Keep permissions unchanged'],acceptance:['Actual regression passes','Manual inspection']});
  state.fail=false;
  await dialog.getByRole('button',{name:'Create task',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[1]).toEqual(state.posts[0]);
});

test('drafts are isolated per workspace, kept when closed and reopened, and never silently moved to another project',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('Task goal',{exact:true}).fill('Unsaved draft for A');
  await dialog.getByLabel('Background (optional)').fill('Background for A');
  await dialog.getByRole('button',{name:'Close',exact:true}).click();
  await page.getByLabel('Select workspace').selectOption('ws-b');
  dialog=await openNew(page);
  await expect(dialog).toContainText('/fixture/b');
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue('');
  await dialog.getByLabel('Task goal',{exact:true}).fill('Unsaved draft for B');
  await dialog.getByRole('button',{name:'Close',exact:true}).click();
  await page.getByLabel('Select workspace').selectOption('ws-a');
  dialog=await openNew(page);
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue('Unsaved draft for A');
  await expect(dialog.getByLabel('Background (optional)')).toHaveValue('Background for A');
});

test('replacing an unsaved draft requires confirmation; cancellation retains original input',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('Task goal',{exact:true}).fill('Draft that must not be lost');
  await dialog.getByRole('button',{name:'Close',exact:true}).click();
  page.once('dialog',prompt=>prompt.dismiss());
  await page.getByRole('button',{name:'Use as new task draft'}).click();
  await expect(page.getByRole('dialog',{name:'Create task'})).toHaveCount(0);
  dialog=await openNew(page);
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue('Draft that must not be lost');
  await dialog.getByRole('button',{name:'Close',exact:true}).click();
  page.once('dialog',prompt=>prompt.accept());
  await page.getByRole('button',{name:'Use as new task draft'}).click();
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue(source.goal);
});

test('more than 100 items is not submitted; edited reused lists are parsed by line and mobile does not overflow',async({page},testInfo)=>{
  const state=await fixture(page);
  await page.getByRole('button',{name:'Use as new task draft'}).click();
  const dialog=page.getByRole('dialog',{name:'Create task'});
  await dialog.getByLabel('Constraints (one per line, optional)').fill(Array.from({length:101},(_,index)=>`Constraints${index}`).join('\n'));
  await expect(dialog.getByRole('alert')).toContainText('each limited to 100 items');
  await expect(dialog.getByRole('button',{name:'Create task',exact:true})).toBeDisabled();
  expect(state.posts).toHaveLength(0);
  await dialog.getByLabel('Constraints (one per line, optional)').fill('Explicit new constraint\nsecond constraint');
  await dialog.getByLabel('Acceptance criteria (one per line)').fill('Explicit new criterion\nsecond criterion');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await dialog.screenshot({path:testInfo.outputPath('task-definition-phone.png')});
  await dialog.getByRole('button',{name:'Create task',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0].constraints).toEqual(['Explicit new constraint','second constraint']);
  expect(state.posts[0].acceptance).toEqual(['Explicit new criterion','second criterion']);
});

test('the form binds the workspace at open time and browser back does not redirect it to another project',async({page})=>{
  const state=await fixture(page);
  await page.getByLabel('Select workspace').selectOption('ws-b');
  const dialog=await openNew(page);
  await dialog.getByLabel('Task goal',{exact:true}).fill('Task belonging to B');
  await dialog.getByLabel('Acceptance criteria (one per line)').fill('Check ownership B');
  await page.goBack();
  await expect(page).toHaveURL(/workspace=ws-a/);
  await expect(dialog).toContainText('/fixture/b');
  await dialog.getByRole('button',{name:'Create task',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0].workspace_id).toBe('ws-b');
});

test('sign-out clears sensitive drafts without persistent browser storage',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('Task goal',{exact:true}).fill('Draft restricted to this page');
  await dialog.getByLabel('Background (optional)').fill('Sensitive background marker');
  await dialog.getByRole('button',{name:'Close',exact:true}).click();
  expect(await page.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}))).not.toContain('Sensitive background marker');
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  await page.getByRole('button',{name:'Sign out of this page',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Continue working'})).toBeVisible();
  dialog=await openNew(page);
  await expect(dialog.getByLabel('Task goal',{exact:true})).toHaveValue('');
  await expect(dialog.getByLabel('Background (optional)')).toHaveValue('');
});

test('real task definitions persist from the form and are actually consumed by the synthetic Runtime; reuse never executes automatically',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-task-definition-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    const response=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}});
    expect(response.status()).toBe(201);
    const workspace=await response.json();
    const launch=await page.request.post('/api/auth/launch',{headers});
    await page.goto((await launch.json()).path);
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    const dialog=await openNew(page);
    await dialog.getByLabel('Task goal',{exact:true}).fill('Inspect complete task definition');
    // User-provided Unicode background must survive the complete task flow.
    await dialog.getByLabel('Background (optional)').fill('Background evidence\nretain Unicode 中文');
    await dialog.getByLabel('Constraints (one per line, optional)').fill('Leave production unchanged\nPreserve original files');
    await dialog.getByLabel('Acceptance criteria (one per line)').fill('Check consumption results\nIndependent manual acceptance');
    await dialog.getByRole('button',{name:'Create task',exact:true}).click();
    await expect(dialog).toHaveCount(0);
    const originalId=new URL(page.url()).searchParams.get('task');
    await page.getByLabel('Select Runtime').selectOption('browser-definition-fixture');
    await page.getByRole('button',{name:'Start execution',exact:true}).click();
    await expect(page.locator('.run-row .badge')).toContainText('Completed');
    const runs=await (await page.request.get(`/api/tasks/${originalId}/runs`,{headers})).json();
    const chunk=await (await page.request.get(`/api/tasks/${originalId}/runs/${runs.runs[0].id}/logs`,{headers})).json();
    const native=JSON.parse(Buffer.from(chunk.data,'base64').toString('utf8'));
    const received=JSON.parse(native.result).received_task;
    expect(received.goal).toBe('Inspect complete task definition');
    expect(received.context).toBe('Background evidence\nretain Unicode 中文');
    expect(received.constraints).toEqual(['Leave production unchanged','Preserve original files']);
    expect(received.acceptance).toEqual(['Check consumption results','Independent manual acceptance']);
    await page.getByRole('button',{name:'Use as new task draft'}).click();
    await dialog.getByLabel('Task goal',{exact:true}).fill('New goal after reuse');
    await dialog.getByRole('button',{name:'Create task',exact:true}).click();
    await expect(dialog).toHaveCount(0);
    const newId=new URL(page.url()).searchParams.get('task');
    expect(newId).not.toBe(originalId);
    expect((await (await page.request.get(`/api/tasks/${newId}/runs`,{headers})).json()).runs).toEqual([]);
    const tasks=(await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json()).tasks;
    expect(tasks.find((task:{id:string})=>task.id===originalId).status).toBe('awaiting_acceptance');
    expect(tasks.find((task:{id:string})=>task.id===newId).context).toBe(received.context);
  } finally {await rm(root,{recursive:true,force:true});}
});
