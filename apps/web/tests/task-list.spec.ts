// The synthetic HTTP fixture verifies only frontend task-list consumption; it does not stand in for real backend, Runtime or model acceptance.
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

test('search tasks by goal, ID, criteria and case', async ({page}) => {
  await openTasks(page);
  const search = page.getByRole('searchbox', {name:'Search tasks'});
  for (const value of ['ALPHA DEPLOYMENT', 'TASK-BETA', 'gAmMa AcCePtAnCe']) {
    await search.fill(value);
    await expect(page.locator('.task-row')).toHaveCount(1);
  }
});

test('filter status and sort stably; clear empty filters while retaining details', async ({page}) => {
  await openTasks(page);
  const rows = page.locator('.task-row strong');
  await expect(rows).toHaveText(['Alpha deployment goal', 'Beta cleanup goal', 'Gamma research goal']);
  await page.getByRole('combobox', {name:'Task order'}).selectOption('oldest');
  await expect(rows).toHaveText(['Gamma research goal', 'Beta cleanup goal', 'Alpha deployment goal']);
  const status = page.getByRole('combobox', {name:'Task status'});
  await expect(status.locator('option[value="succeeded"]')).toHaveText('Completed');
  await expect(status.locator('option[value="mystery_state"]')).toHaveText('mystery_state');
  await status.selectOption('mystery_state');
  await expect(page.locator('.task-row')).toHaveCount(1);
  await status.selectOption('succeeded');
  await expect(page.locator('.task-row')).toHaveCount(1);
  await status.selectOption('');
  await page.locator('.task-row').filter({hasText:'Alpha deployment goal'}).click();
  await page.getByRole('searchbox', {name:'Search tasks'}).fill('Does not exist');
  await expect(page.getByText('No matching tasks',{exact:true})).toBeVisible();
  await page.getByRole('button', {name:'Clear filters'}).click();
  await expect(page.locator('.task-row')).toHaveCount(3);
  await expect(page.locator('.inspector h2')).toHaveText('Alpha deployment goal');
});

test('workspace switch resets filters and narrow screens have no horizontal overflow', async ({page}) => {
  await openTasks(page);
  await page.getByRole('searchbox', {name:'Search tasks'}).fill('alpha');
  await page.getByRole('combobox', {name:'Select workspace'}).selectOption('ws-b');
  await expect(page).toHaveURL(/workspace=ws-b/);
  await expect(page.locator('.task-row').filter({hasText:'Workspace B only goal'})).toBeVisible();
  await expect(page.getByRole('searchbox', {name:'Search tasks'})).toHaveValue('');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
});

test('workspace charts show every status and share the task filter', async ({page}) => {
  await openTasks(page);
  const charts = page.getByRole('region', {name:'Workspace task breakdown'});
  await expect(charts.locator('.state-ring strong')).toHaveText('3');
  await expect(charts.locator('.task-histogram li')).toHaveCount(14);
  const unknown = charts.getByRole('button', {name:'Filter tasks by mystery_state (1)'});
  await unknown.click();
  await expect(page.getByLabel('Task status', {exact:true})).toHaveValue('mystery_state');
  await expect(page.locator('.task-row strong')).toHaveText(['Gamma research goal']);
  await unknown.click();
  await expect(page.locator('.task-row')).toHaveCount(3);
  await page.getByLabel('Select workspace').selectOption('ws-b');
  await expect(charts.locator('.state-ring strong')).toHaveText('1');
  await expect(unknown).toHaveCount(0);
});
