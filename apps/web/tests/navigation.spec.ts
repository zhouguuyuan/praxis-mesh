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

test('导航在空间、任务、历史记录和刷新间保持 URL 选择', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/');
  await expectQuery(page,{page:'overview',workspace:'ws-a'});
  state.workspaceOrder = [workspaceB,workspaceA];
  await page.reload();
  await expect(page.getByLabel('选择工作空间')).toHaveValue('ws-a');

  await page.getByRole('combobox',{name:'选择工作空间'}).selectOption('ws-b');
  await expectQuery(page,{page:'overview',workspace:'ws-b'});
  await page.getByRole('button',{name:/task-b goal/}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await page.getByRole('button',{name:'设置',exact:true}).click();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});
  const historyLength = await page.evaluate(() => history.length);
  await page.getByRole('button',{name:'设置',exact:true}).click();
  expect(await page.evaluate(() => history.length)).toBe(historyLength);

  await page.goBack();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await page.goForward();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});

  state.workspaceOrder = [workspaceA,workspaceB];
  await page.reload();
  await expectQuery(page,{page:'settings',workspace:'ws-b',task:'task-b'});
  // 通用 fixture 的不兼容响应必须留在面板内，不能使整页和导航崩溃。
  await expect(page.getByRole('alert')).toContainText('部署状态响应格式不兼容');
  await page.getByRole('button',{name:'任务',exact:true}).click();
  await expect(page.locator('.run-panel')).toContainText('task-b goal');
  expect(page.url()).not.toContain('task-b goal');
});

test('任务 URL 必须属于当前工作空间后才读取运行和事件', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/?page=tasks&workspace=ws-b&task=task-a');

  await expect(page.getByRole('alert')).toContainText('此任务不在当前工作空间中，可能已移除或链接不匹配。');
  expect(state.runRequests).not.toContain('/api/tasks/task-a/runs');
  expect(state.eventTaskIds).not.toContain('task-a');

  await page.getByRole('button',{name:/task-b goal/}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-b',task:'task-b'});
  await expect(page.locator('.run-panel')).toContainText('task-b goal');
});

test('失效工作空间链接可恢复到首个可用空间并清除任务', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/?page=tasks&workspace=missing&task=ghost');

  await expect(page.getByRole('alert')).toContainText('此工作空间不可用，可能已移除或链接已失效。');
  expect(state.taskListRequests).toEqual([]);
  expect(state.runRequests).toEqual([]);
  expect(state.eventTaskIds).toEqual([]);

  await page.getByRole('button',{name:'返回可用工作空间',exact:true}).click();
  await expectQuery(page,{page:'tasks',workspace:'ws-a'});
  await expect(page.getByText('task-a goal',{exact:true})).toBeVisible();
  expect(state.taskListRequests).not.toContain('missing');
});

test('主题刷新保持且存储异常时仍可切换', async ({page}) => {
  const state = makeState();
  await fixture(page,state);
  await page.goto('/');
  await page.getByRole('button',{name:'切换浅色主题',exact:true}).click();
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
  await storagePage.getByRole('button',{name:'切换浅色主题',exact:true}).click();
  await expect(storagePage.locator('html')).toHaveAttribute('data-theme','light');
  expect(errors).toEqual([]);
  await storagePage.close();
});
