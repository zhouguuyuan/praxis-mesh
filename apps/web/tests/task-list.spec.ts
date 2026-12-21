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

test('大列表按页显示，排序、统计、目录和任务搜索不受当前页限制',async({page})=>{
  await fixture(page);
  const spaces=Array.from({length:610},(_,i)=>({...workspaces[0],id:`w${i}`,root:`/group-${i}/project`}));
  const many=Array.from({length:1000},(_,i)=>({...tasks['ws-a'][0],workspace_id:'w0',id:`item-${i}`,
    goal:`目标 ${i}`,created_at:2000-i,status:i%2?'pending':'running',acceptance:[`证据 ${i}`]}));
  await page.route('**/api/workspaces',r=>r.fulfill({json:{workspaces:spaces}}));
  await page.route('**/api/tasks?*',r=>r.fulfill({json:{tasks:new URL(r.request().url()).searchParams.get('workspace_id')==='w0'?many:[]}}));
  await page.setViewportSize({width:320,height:640});
  await page.goto('/?page=tasks&workspace=w0');
  const rows=page.locator('.task-row');
  await expect(rows).toHaveCount(30);
  await expect(page.locator('.status-options b')).toHaveText(['500','500']);
  await page.getByRole('button',{name:'下一页'}).last().click();
  await expect(rows.first()).toContainText('item-30');
  await expect(page.locator('.task-list-summary')).toBeInViewport();
  await page.locator('.status-options button').first().click();
  await expect(rows.first()).toContainText('item-0');
  await expect(page.locator('.task-list-summary')).toContainText('匹配 500 / 共 1000');
  await page.getByLabel('任务状态',{exact:true}).selectOption('');
  await page.getByLabel('任务排序').selectOption('oldest');
  await expect(rows.first()).toContainText('item-999');
  await page.getByRole('button',{name:'下一页'}).first().click();
  await page.getByLabel('搜索任务').fill('证据 999');
  await expect(rows).toHaveCount(1);
  await rows.first().click();
  await expect(page.locator('.run-panel')).toContainText('目标 999');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.setViewportSize({width:768,height:320});
  const picker=page.getByRole('button',{name:'选择工作空间'});
  await expect(picker).toHaveAttribute('title','/group-0/project');
  await picker.click();
  const dialog=page.getByRole('dialog');
  await expect(dialog.getByRole('searchbox')).toBeFocused();
  await expect(dialog.locator('[aria-current=true]')).toHaveText('/group-0/project');
  await expect(dialog.locator('.finder-list button')).toHaveCount(31);
  await dialog.getByRole('button',{name:/更多目录/}).click();
  await expect(dialog.getByText('/group-59/project')).toBeVisible();
  const search=dialog.getByRole('searchbox');
  await search.fill('group-609');
  await search.press('ArrowDown');
  await expect(dialog.getByText('/group-609/project')).toBeFocused();
  await expect(dialog.getByText('/group-609/project')).toBeInViewport();
  await page.keyboard.press('Enter');
  await expect(page).toHaveURL(/page=tasks.*workspace=w609/);
  await expect(picker).toHaveAttribute('title','/group-609/project');
  await expect(page.locator('.run-panel')).toHaveCount(0);
  await expect(rows).toHaveCount(0);
});

test('跨页逐项查看，往返运行页保留筛选和排序，定位任务可清除冲突筛选',async({page},info)=>{
  await fixture(page);
  const many=Array.from({length:65},(_,i)=>({...tasks['ws-a'][0],id:`row-${i}`,goal:`核对批次 ${i}`,created_at:i,status:i%2?'running':'succeeded'}));
  await page.route('**/api/tasks?*',r=>r.fulfill({json:{tasks:many}}));
  const writes:string[]=[];
  page.on('request',r=>{if(r.method()!=='GET')writes.push(r.method());});
  await page.goto('/?page=tasks&workspace=ws-a');
  const search=page.getByRole('searchbox',{name:'搜索任务'});
  await search.fill('核对批次');
  await page.getByLabel('任务状态',{exact:true}).selectOption('running');
  await page.getByLabel('任务排序').selectOption('oldest');
  await page.getByRole('button',{name:'下一页'}).first().click();
  const rows=page.locator('.task-row');
  await expect(rows.first()).toContainText('row-61');
  await rows.first().click();
  await page.getByRole('button',{name:'任务运行',exact:true}).click();
  await page.goBack();
  await expect(search).toHaveValue('核对批次',{timeout:2000});
  await expect(page.getByLabel('任务排序')).toHaveValue('oldest');
  await expect(page.getByLabel('任务状态',{exact:true})).toHaveValue('running');
  await expect(rows).toHaveCount(2);
  expect(decodeURIComponent(page.url())).not.toContain('核对');
  const walk=page.getByRole('group',{name:'浏览匹配任务'});
  await expect(walk).toContainText('31 / 32');
  await walk.getByText('上一个').click();
  await expect(page.locator('.run-panel')).toContainText('核对批次 59');
  await expect(rows.last()).toHaveAttribute('aria-current','true');
  await walk.getByText('下一个').click();
  await walk.getByText('下一个').click();
  await expect(walk.getByText('下一个')).toBeDisabled();
  await expect(page.locator('.run-panel')).toContainText('核对批次 63');
  await page.setViewportSize({width:320,height:680});
  await walk.scrollIntoViewIfNeeded();
  await page.screenshot({path:info.outputPath('mobile.png')});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await search.fill('没有这项');
  await expect(walk).toContainText('不在筛选结果中');
  await walk.getByText('清除筛选并定位').click();
  await expect(search).toHaveValue('');
  const selected=page.locator('.task-row[aria-current=true]');
  await expect(selected).toContainText('row-63');
  await expect(selected).toBeFocused();
  await expect(selected).toBeInViewport();
  await selected.click();
  await expect(walk).toBeInViewport();
  await expect(walk).toContainText('64 / 65');
  expect(writes).toEqual([]);
});
