// 合成 HTTP 夹具只验证前端任务列表消费，不冒充真实后端、Runtime 或模型验收。
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const workspaces = [
  {id:'ws-a',root:'/fixture/workspace-a',kind:'persistent',status:'active',touched_at:1},
  {id:'ws-b',root:'/fixture/workspace-b',kind:'persistent',status:'active',touched_at:1},
];
const tasks = {
  'ws-a': [
    {id:'task-alpha',workspace_id:'ws-a',slice_id:'slice-a',goal:'Alpha deployment goal',status:'running',created_at:300,acceptance:['Alpha acceptance proof']},
    {id:'task-beta',workspace_id:'ws-a',slice_id:'slice-b',goal:'Beta cleanup goal',status:'succeeded',created_at:200,acceptance:['Beta acceptance proof']},
    {id:'task-gamma',workspace_id:'ws-a',slice_id:'slice-c',goal:'Gamma research goal',status:'mystery_state',created_at:100,acceptance:['Gamma acceptance proof']},
  ],
  'ws-b': [{id:'task-b-only',workspace_id:'ws-b',slice_id:'slice-b',goal:'Workspace B only goal',status:'pending',created_at:400,acceptance:['B acceptance proof']}],
};

async function fixture(page: Page) {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    let body: unknown = {};
    if (url.pathname === '/api/workspaces') body = {workspaces};
    else if (url.pathname === '/api/tasks') body = {tasks: tasks[url.searchParams.get('workspace_id') as keyof typeof tasks] ?? []};
    else if (url.pathname === '/api/runtimes') body = {runtimes: []};
    else if (/^\/api\/tasks\/[^/]+\/runs$/.test(url.pathname)) body = {runs: []};
    else if (url.pathname === '/api/events') body = {events: []};
    else if (url.pathname.endsWith('/stream')) return route.fulfill({status:200,contentType:'text/event-stream',body:': fixture\n\n'});
    else body = {capabilities:{}};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

async function openTasks(page: Page) {
  await fixture(page);
  await page.goto('/?page=tasks&workspace=ws-a');
  await expect(page.locator('.task-row').filter({hasText:'Alpha deployment goal'})).toBeVisible();
}

test('按目标、ID、验收条件和大小写搜索任务', async ({page}) => {
  await openTasks(page);
  const search = page.getByRole('searchbox', {name:'搜索任务'});
  for (const value of ['ALPHA DEPLOYMENT', 'TASK-BETA', 'gAmMa AcCePtAnCe']) {
    await search.fill(value);
    await expect(page.locator('.task-row')).toHaveCount(1);
  }
});

test('按状态筛选并稳定排序，清除无结果筛选后保留详情', async ({page}) => {
  await openTasks(page);
  const rows = page.locator('.task-row strong');
  await expect(rows).toHaveText(['Alpha deployment goal', 'Beta cleanup goal', 'Gamma research goal']);
  await page.getByRole('combobox', {name:'任务排序'}).selectOption('oldest');
  await expect(rows).toHaveText(['Gamma research goal', 'Beta cleanup goal', 'Alpha deployment goal']);
  const status = page.getByRole('combobox', {name:'任务状态'});
  await expect(status.locator('option[value="succeeded"]')).toHaveText('已完成');
  await expect(status.locator('option[value="mystery_state"]')).toHaveText('mystery_state');
  await status.selectOption('mystery_state');
  await expect(page.locator('.task-row')).toHaveCount(1);
  await status.selectOption('succeeded');
  await expect(page.locator('.task-row')).toHaveCount(1);
  await status.selectOption('');
  await page.locator('.task-row').filter({hasText:'Alpha deployment goal'}).click();
  await page.getByRole('searchbox', {name:'搜索任务'}).fill('不存在');
  await expect(page.getByText('没有匹配的任务',{exact:true})).toBeVisible();
  await page.getByRole('button', {name:'清除筛选'}).click();
  await expect(page.locator('.task-row')).toHaveCount(3);
  await expect(page.locator('.inspector h2')).toHaveText('Alpha deployment goal');
});

test('切换工作空间重置筛选且窄屏不产生水平溢出', async ({page}) => {
  await openTasks(page);
  await page.getByRole('searchbox', {name:'搜索任务'}).fill('alpha');
  await page.getByRole('combobox', {name:'选择工作空间'}).selectOption('ws-b');
  await expect(page).toHaveURL(/workspace=ws-b/);
  await expect(page.locator('.task-row').filter({hasText:'Workspace B only goal'})).toBeVisible();
  await expect(page.getByRole('searchbox', {name:'搜索任务'})).toHaveValue('');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});
