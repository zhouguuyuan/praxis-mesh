import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const TOKEN = 'browser-integration-test-only';
const API_HEADERS = {Authorization: `Bearer ${TOKEN}`};

type Workspace = {id: string; root: string};
type Task = {id: string; workspace_id: string; goal: string; acceptance: string[]};

async function connectWorkbench(page: Page) {
  await page.goto('/');
  await expect(page.getByText('平台未连接', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: '设置', exact: true}).click();
  await page.getByLabel(/本机平台访问令牌/).fill(TOKEN);
  await page.getByRole('button', {name: '应用当前页面连接', exact: true}).click();
  await expect(page.getByText('本机平台已连接', {exact: true})).toBeVisible();
}

async function registerWorkspace(page: Page, root: string): Promise<Workspace> {
  const response = await page.request.post('/api/workspaces', {
    headers: API_HEADERS,
    data: {path: root, kind: 'temporary'},
  });
  expect(response.status()).toBe(201);
  return response.json() as Promise<Workspace>;
}

async function listWorkspaces(page: Page): Promise<Workspace[]> {
  const response = await page.request.get('/api/workspaces', {headers: API_HEADERS});
  expect(response.status()).toBe(200);
  const body = await response.json() as {workspaces: Workspace[]};
  return body.workspaces;
}

function taskEndpoint(url: URL) {
  return url.pathname === '/api/tasks' && url.searchParams.has('workspace_id');
}

test('接入新目录后自动选中并创建未启动任务', async ({page}) => {
  const firstRoot = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-first-'));
  const newRoot = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-new-'));
  try {
    const firstWorkspace = await registerWorkspace(page, firstRoot);
    await connectWorkbench(page);
    await page.getByLabel('选择工作空间').selectOption(firstWorkspace.id);

    await page.getByRole('button', {name: '工作空间', exact: true}).click();
    await page.getByRole('button', {name: '接入目录', exact: true}).click();
    const attachDialog = page.getByRole('dialog').filter({hasText: '本机绝对路径'});
    await attachDialog.getByLabel('本机绝对路径').fill(newRoot);
    await attachDialog.getByLabel('空间策略').selectOption('temporary');
    await attachDialog.getByRole('button', {name: '登记临时工作空间', exact: true}).click();
    await expect(attachDialog).toBeHidden();

    const workspaces = await listWorkspaces(page);
    const workspace = workspaces.find(item => item.root === newRoot);
    expect(workspace).toBeTruthy();
    await expect(page.getByLabel('选择工作空间')).toHaveValue(workspace!.id);
    await expect(page.locator('.page-heading')).toContainText(newRoot);

    const goal = '  检查新目录任务  ';
    const acceptance = '  目录可访问  \n每行条件都应保留语义   ';
    await page.getByRole('button', {name: '新任务', exact: true}).click();
    const taskDialog = page.getByRole('dialog').filter({hasText: '任务目标'});
    await taskDialog.getByLabel('任务目标').fill(goal);
    await taskDialog.getByLabel('验收条件（每行一项）').fill(acceptance);
    await taskDialog.getByRole('button', {name: '创建任务', exact: true}).click();
    await expect(taskDialog).toBeHidden();
    await expect(page.locator('.page-heading')).toContainText(newRoot);
    await expect(page.locator('.task-row.selected')).toContainText(goal.trim());
    await expect(page.locator('.run-panel')).toBeVisible();

    const tasksResponse = await page.request.get(`/api/tasks?workspace_id=${encodeURIComponent(workspace!.id)}`, {
      headers: API_HEADERS,
    });
    expect(tasksResponse.status()).toBe(200);
    const tasks = (await tasksResponse.json() as {tasks: Task[]}).tasks;
    expect(tasks).toHaveLength(1);
    expect(tasks[0].workspace_id).toBe(workspace!.id);
    expect(tasks[0].goal).toBe(goal.trim());
    expect(tasks[0].acceptance).toEqual(['目录可访问', '每行条件都应保留语义']);

    const runsResponse = await page.request.get(`/api/tasks/${tasks[0].id}/runs`, {headers: API_HEADERS});
    expect(runsResponse.status()).toBe(200);
    expect((await runsResponse.json() as {runs: unknown[]}).runs).toEqual([]);
  } finally {
    await rm(firstRoot, {recursive: true, force: true});
    await rm(newRoot, {recursive: true, force: true});
  }
});

test('创建任务失败时保留表单并可修正后重试', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-create-'));
  let failNextCreate = true;
  const createEndpoint = (url: URL) => url.pathname === '/api/tasks';
  try {
    const workspace = await registerWorkspace(page, root);
    await page.route(createEndpoint, async route => {
      if (route.request().method() === 'POST' && failNextCreate) {
        failNextCreate = false;
        await route.fulfill({
          status: 400,
          contentType: 'application/json',
          body: JSON.stringify({detail: '测试任务创建失败'}),
        });
        return;
      }
      await route.continue();
    });
    await connectWorkbench(page);
    await page.getByLabel('选择工作空间').selectOption(workspace.id);

    await page.getByRole('button', {name: '新任务', exact: true}).click();
    const taskDialog = page.getByRole('dialog').filter({hasText: '任务目标'});
    const initialGoal = '首次提交的任务目标';
    const initialAcceptance = '首次提交的验收条件';
    const correctedGoal = '修正后重试的任务';
    const correctedAcceptance = '修正后可以创建';
    await taskDialog.getByLabel('任务目标').fill(initialGoal);
    await taskDialog.getByLabel('验收条件（每行一项）').fill(initialAcceptance);
    await taskDialog.getByRole('button', {name: '创建任务', exact: true}).click();

    await expect(taskDialog).toBeVisible();
    await expect(taskDialog.getByLabel('任务目标')).toHaveValue(initialGoal);
    await expect(taskDialog.getByLabel('验收条件（每行一项）')).toHaveValue(initialAcceptance);
    await expect(taskDialog.getByRole('alert')).toContainText('测试任务创建失败');

    await taskDialog.getByLabel('任务目标').fill(correctedGoal);
    await taskDialog.getByLabel('验收条件（每行一项）').fill(correctedAcceptance);
    await taskDialog.getByRole('button', {name: '创建任务', exact: true}).click();
    await expect(taskDialog).toBeHidden();
    await expect(page.locator('.task-row.selected')).toContainText(correctedGoal);
    await page.getByRole('button', {name: '新任务', exact: true}).click();
    const reopenedDialog = page.getByRole('dialog').filter({hasText: '任务目标'});
    await expect(reopenedDialog.getByRole('alert')).toHaveCount(0);
  } finally {
    await page.unroute(createEndpoint);
    await rm(root, {recursive: true, force: true});
  }
});

test('任务加载和读取失败时不显示伪造空状态', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-load-'));
  let releaseTasks: () => void = () => undefined;
  const tasksPending = new Promise<void>(resolve => { releaseTasks = resolve; });
  try {
    const workspace = await registerWorkspace(page, root);
    await page.route(taskEndpoint, async route => {
      await tasksPending;
      await route.continue();
    });
    await connectWorkbench(page);
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button', {name: '任务', exact: true}).click();
    await expect(page.getByRole('status')).toContainText('正在读取任务…');
    await expect(page.getByText('尚无任务', {exact: true})).toHaveCount(0);

    releaseTasks();
    await expect(page.getByText('尚无任务', {exact: true})).toBeVisible();
    await page.unroute(taskEndpoint);

    await page.route(taskEndpoint, async route => {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({detail: '测试任务读取失败'}),
      });
    });
    await page.getByRole('button', {name: '刷新数据', exact: true}).click();
    await expect(page.getByRole('alert')).toContainText('测试任务读取失败');
    await expect(page.getByRole('button', {name: '重试读取任务', exact: true})).toBeVisible();
    await expect(page.getByText('尚无任务', {exact: true})).toHaveCount(0);

    await page.unroute(taskEndpoint);
    await page.getByRole('button', {name: '重试读取任务', exact: true}).click();
    await expect(page.getByText('尚无任务', {exact: true})).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);
  } finally {
    releaseTasks();
    await page.unroute(taskEndpoint);
    await rm(root, {recursive: true, force: true});
  }
});
