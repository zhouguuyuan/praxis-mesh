import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const workspaceA = {id:'ws-a',root:'/fixture/a',kind:'persistent',status:'active',touched_at:1};
const workspaceB = {id:'ws-b',root:'/fixture/b',kind:'persistent',status:'active',touched_at:2};
const taskA = {id:'task-a',workspace_id:'ws-a',goal:'task-a goal',acceptance:[],status:'pending',created_at:1,slice_id:null};
const taskB = {id:'task-b',workspace_id:'ws-b',goal:'task-b goal',acceptance:[],status:'pending',created_at:2,slice_id:null};

type FixtureState = {
  workspaceOrder: typeof workspaceA[];
  taskListRequests: string[];
  runRequests: string[];
  eventTaskIds: string[];
};

function makeState(): FixtureState {
  return {workspaceOrder:[workspaceA,workspaceB],taskListRequests:[],runRequests:[],eventTaskIds:[]};
}

async function fixture(page: Page, state: FixtureState) {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    let body: unknown = {capabilities:{}};
    if (url.pathname === '/api/workspaces') {
      body = {workspaces:state.workspaceOrder};
    } else if (url.pathname === '/api/tasks') {
      const workspaceId = url.searchParams.get('workspace_id') ?? '';
      state.taskListRequests.push(workspaceId);
      body = {tasks:workspaceId === 'ws-a' ? [taskA] : workspaceId === 'ws-b' ? [taskB] : []};
    } else if (/^\/api\/tasks\/[^/]+\/runs$/.test(url.pathname)) {
      state.runRequests.push(url.pathname);
      body = {runs:[]};
    } else if (url.pathname === '/api/events' || url.pathname.endsWith('/stream')) {
      const taskId = url.searchParams.get('task_id');
      if (taskId) state.eventTaskIds.push(taskId);
      if (url.pathname.endsWith('/stream')) {
        return route.fulfill({status:200,contentType:'text/event-stream',body:': fixture\n\n'});
      }
      body = {events:[]};
    } else if (url.pathname === '/api/runtimes') {
      body = {runtimes:[]};
    } else if (url.pathname.endsWith('/map')) {
      body = null;
    }
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

async function expectQuery(page: Page, query: Record<string,string>) {
  await expect.poll(() => page.evaluate(() => Object.fromEntries(new URL(location.href).searchParams))).toEqual(query);
}

test('navigation keeps URL selection across workspaces, tasks, history and reloads', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/');
  const brand = page.getByRole('link', {name:'PraxisMesh overview', exact:true});
  await expect(brand).toBeVisible();
  await expect(brand.locator('svg.type-art')).toBeVisible();
  await expectQuery(page,{page:'overview',workspace:'ws-a'});
  state.workspaceOrder = [workspaceB,workspaceA];
  await page.reload();
  await expect(page.getByLabel('Select workspace')).toHaveValue('ws-a');

  await page.getByRole('combobox',{name:'Select workspace'}).selectOption('ws-b');
  await expectQuery(page,{page:'overview',workspace:'ws-b'});
  await page.getByRole('button',{name:/task-b goal/}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});
  const historyLength = await page.evaluate(() => history.length);
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  expect(await page.evaluate(() => history.length)).toBe(historyLength);

  await page.goBack();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await page.goForward();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});

  state.workspaceOrder = [workspaceA,workspaceB];
  await page.reload();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});
  await expect(page.getByRole('alert')).toContainText('Incompatible deployment status response');
  await page.getByRole('button',{name:'Tasks',exact:true}).click();
  await expect(page.locator('.run-panel')).toContainText('task-b goal');
  expect(page.url()).not.toContain('task-b goal');
});

test('a task URL must belong to the current workspace before runs and events are read', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/?page=tasks&workspace=ws-b&task=task-a');

  await expect(page.getByRole('alert')).toContainText('This task is not in the current workspace; it may have been removed or the link does not match.');
  expect(state.runRequests).not.toContain('/api/tasks/task-a/runs');
  expect(state.eventTaskIds).not.toContain('task-a');

  await page.getByRole('button',{name:/task-b goal/}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await expect(page.locator('.run-panel')).toContainText('task-b goal');
});

test('invalid workspace link recovers to first available workspace and clears task', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/?page=tasks&workspace=missing&task=ghost');

  await expect(page.getByRole('alert')).toContainText('This workspace is unavailable; it may have been removed or its link is broken.');
  expect(state.taskListRequests).toEqual([]);
  expect(state.runRequests).toEqual([]);
  expect(state.eventTaskIds).toEqual([]);

  await page.getByRole('button',{name:'Return to an available workspace',exact:true}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-a'});
  await expect(page.getByText('task-a goal',{exact:true})).toBeVisible();
  expect(state.taskListRequests).not.toContain('missing');
});

test('theme survives reload and remains switchable when storage fails', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/');
  await page.getByRole('button',{name:'Switch to light theme',exact:true}).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');
  expect(await page.evaluate(() => localStorage.getItem('praxismesh-workbench-theme'))).toBe('light');
  await page.reload();
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');

  const storagePage = await page.context().newPage();
  const errors: Error[] = [];
  storagePage.on('pageerror',error=>errors.push(error));
  await storagePage.addInitScript(() => {
    Storage.prototype.getItem = () => { throw new Error('fixture storage read failure'); };
    Storage.prototype.setItem = () => { throw new Error('fixture storage write failure'); };
  });
  await fixture(storagePage,makeState());
  await storagePage.goto('/');
  await storagePage.getByRole('button',{name:'Switch to light theme',exact:true}).click();
  await expect(storagePage.locator('html')).toHaveAttribute('data-theme','light');
  expect(errors).toEqual([]);
  await storagePage.close();
});
