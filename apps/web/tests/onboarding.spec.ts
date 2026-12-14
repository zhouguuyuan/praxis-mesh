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
  await expect(page.getByText('Platform disconnected', {exact: true})).toBeVisible();
  await page.getByRole('button', {name: 'Settings', exact: true}).click();
  await page.getByLabel(/local platform access token/).fill(TOKEN);
  await page.getByRole('button', {name: 'Apply connection to this page', exact: true}).click();
  await expect(page.getByText('Local platform connected', {exact: true})).toBeVisible();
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

test('connecting a new directory selects it and creates an unstarted task', async ({page}) => {
  const firstRoot = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-first-'));
  const newRoot = await mkdtemp(join(tmpdir(), 'praxismesh-onboarding-new-'));
  try {
    const firstWorkspace = await registerWorkspace(page, firstRoot);
    await connectWorkbench(page);
    await page.getByLabel('Select workspace').selectOption(firstWorkspace.id);

    await page.getByRole('button', {name: 'Workspaces', exact: true}).click();
    await page.getByRole('button', {name: 'Connect directory', exact: true}).click();
    const attachDialog = page.getByRole('dialog').filter({hasText: 'Absolute local path'});
    await attachDialog.getByLabel('Absolute local path').fill(newRoot);
    await attachDialog.getByLabel('Workspace policy').selectOption('temporary');
    await attachDialog.getByRole('button', {name: 'Register temporary workspace', exact: true}).click();
    await expect(attachDialog).toBeHidden();

    const workspaces = await listWorkspaces(page);
    const workspace = workspaces.find(item => item.root === newRoot);
    expect(workspace).toBeTruthy();
    await expect(page.getByLabel('Select workspace')).toHaveValue(workspace!.id);
    await expect(page.locator('.page-heading')).toContainText(newRoot);

    const goal = '  Inspect new directory task  ';
    const acceptance = '  Directory accessible  \nEvery criterion retains its meaning   ';
    await page.getByRole('button', {name: 'New task', exact: true}).click();
    const taskDialog = page.getByRole('dialog').filter({hasText: 'Task goal'});
    await taskDialog.getByLabel('Task goal').fill(goal);
    await taskDialog.getByLabel('Acceptance criteria (one per line)').fill(acceptance);
    await taskDialog.getByRole('button', {name: 'Create task', exact: true}).click();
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
    expect(tasks[0].acceptance).toEqual(['Directory accessible', 'Every criterion retains its meaning']);

    const runsResponse = await page.request.get(`/api/tasks/${tasks[0].id}/runs`, {headers: API_HEADERS});
    expect(runsResponse.status()).toBe(200);
    expect((await runsResponse.json() as {runs: unknown[]}).runs).toEqual([]);
  } finally {
    await rm(firstRoot, {recursive: true, force: true});
    await rm(newRoot, {recursive: true, force: true});
  }
});

test('task creation failure retains form for correction and retry', async ({page}) => {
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
          body: JSON.stringify({detail: 'Test task creation failure'}),
        });
        return;
      }
      await route.continue();
    });
    await connectWorkbench(page);
    await page.getByLabel('Select workspace').selectOption(workspace.id);

    await page.getByRole('button', {name: 'New task', exact: true}).click();
    const taskDialog = page.getByRole('dialog').filter({hasText: 'Task goal'});
    const initialGoal = 'Initial submitted task goal';
    const initialAcceptance = 'Initial submitted criterion';
    const correctedGoal = 'Corrected task for retry';
    const correctedAcceptance = 'Can create after correction';
    await taskDialog.getByLabel('Task goal').fill(initialGoal);
    await taskDialog.getByLabel('Acceptance criteria (one per line)').fill(initialAcceptance);
    await taskDialog.getByRole('button', {name: 'Create task', exact: true}).click();

    await expect(taskDialog).toBeVisible();
    await expect(taskDialog.getByLabel('Task goal')).toHaveValue(initialGoal);
    await expect(taskDialog.getByLabel('Acceptance criteria (one per line)')).toHaveValue(initialAcceptance);
    await expect(taskDialog.getByRole('alert')).toContainText('Test task creation failure');

    await taskDialog.getByLabel('Task goal').fill(correctedGoal);
    await taskDialog.getByLabel('Acceptance criteria (one per line)').fill(correctedAcceptance);
    await taskDialog.getByRole('button', {name: 'Create task', exact: true}).click();
    await expect(taskDialog).toBeHidden();
    await expect(page.locator('.task-row.selected')).toContainText(correctedGoal);
    await page.getByRole('button', {name: 'New task', exact: true}).click();
    const reopenedDialog = page.getByRole('dialog').filter({hasText: 'Task goal'});
    await expect(reopenedDialog.getByRole('alert')).toHaveCount(0);
  } finally {
    await page.unroute(createEndpoint);
    await rm(root, {recursive: true, force: true});
  }
});

test('task loading and read failures never show a fabricated empty state', async ({page}) => {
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
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button', {name: 'Tasks', exact: true}).click();
    await expect(page.getByRole('status')).toContainText('Reading tasks…');
    await expect(page.getByText('No tasks yet', {exact: true})).toHaveCount(0);

    releaseTasks();
    await expect(page.getByText('No tasks yet', {exact: true})).toBeVisible();
    await page.unroute(taskEndpoint);

    await page.route(taskEndpoint, async route => {
      await route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({detail: 'Test task read failure'}),
      });
    });
    await page.getByRole('button', {name: 'Refresh data', exact: true}).click();
    await expect(page.getByRole('alert')).toContainText('Test task read failure');
    await expect(page.getByRole('button', {name: 'Retry reading tasks', exact: true})).toBeVisible();
    await expect(page.getByText('No tasks yet', {exact: true})).toHaveCount(0);

    await page.unroute(taskEndpoint);
    await page.getByRole('button', {name: 'Retry reading tasks', exact: true}).click();
    await expect(page.getByText('No tasks yet', {exact: true})).toBeVisible();
    await expect(page.getByRole('alert')).toHaveCount(0);
  } finally {
    releaseTasks();
    await page.unroute(taskEndpoint);
    await rm(root, {recursive: true, force: true});
  }
});
