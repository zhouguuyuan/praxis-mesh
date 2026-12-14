import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers = {Authorization: 'Bearer browser-integration-test-only'};

async function connect(page: Page) {
  await page.getByRole('button', {name: 'Settings', exact: true}).click();
  await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
  await page.getByRole('button', {name: 'Apply connection to this page', exact: true}).click();
}

async function post(page: Page, path: string, data: unknown) {
  const response = await page.request.post(`/api${path}`, {headers, data});
  expect(response.ok(), await response.text()).toBe(true);
  return response.json();
}

async function seed(page: Page, root: string) {
  const paths = [join(root, 'first'), join(root, 'second')];
  for (const path of paths) await mkdir(path);
  const workspaces = [];
  for (const path of paths) workspaces.push(await post(page, '/workspaces', {path, kind: 'persistent'}));
  const org = await post(page, '/organizations', {name: 'Directive environment browser acceptance', workspace_id: workspaces[0].id});
  await post(page, `/organizations/${org.id}/workspaces`, {workspace_id: workspaces[1].id});
  const role = await post(page, `/organizations/${org.id}/roles`, {name: 'Ongoing research'});
  await page.getByRole('button', {name: 'Refresh data', exact: true}).click();
  await page.getByLabel('Select workspace').selectOption(workspaces[0].id);
  await page.getByRole('button', {name: 'Agent', exact: true}).click();
  return {org, role, workspaces};
}

test('directives explicitly choose the current project or cross-environment; persisted history shows the real scope and resets after switching', async ({page}, testInfo) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-scope-'));
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto('/');
    await connect(page);
    const {org, role, workspaces} = await seed(page, root);
    const panel = page.getByRole('region', {name: 'Organization and assignments', exact: true});
    await panel.getByLabel('Human input intent').selectOption('directive');
    await expect(panel.getByLabel('Directive environment scope')).toHaveValue('current');
    await panel.getByLabel('Original content', {exact: true}).fill('Data constraint for current environment only');
    const sent = page.waitForResponse(response => response.url().endsWith('/interact') && response.request().method() === 'POST');
    await panel.getByRole('button', {name: 'Save and send to this responsibility', exact: true}).click();
    const first = await (await sent).json();
    expect(first.workspace_id).toBe(workspaces[0].id);
    expect(first.role_id).toBe(role.id);
    await expect(panel.getByRole('status').getByRole('region', {name: 'Saved directive scope'})).toContainText(workspaces[0].id);

    await panel.getByLabel('Directive environment scope').selectOption('organization');
    await panel.getByLabel('Original content', {exact: true}).fill('Same responsibility retains actual errors across environments');
    const secondSent = page.waitForResponse(response => response.url().endsWith('/interact') && response.request().method() === 'POST');
    await panel.getByRole('button', {name: 'Save and send to this responsibility', exact: true}).click();
    const second = await (await secondSent).json();
    expect(second.workspace_id).toBeNull();
    expect(second.role_id).toBe(role.id);
    await expect(panel.getByRole('status').getByRole('region', {name: 'Saved directive scope'})).toContainText('All working environments in this organization');
    await expect(panel.getByLabel('Directive environment scope')).toHaveValue('current');

    await panel.getByLabel('Directive environment scope').selectOption('organization');
    await page.getByLabel('Select workspace').selectOption(workspaces[1].id);
    // App Switching Workspace rebuilds the workbench; intent is selected again and old form state is not treated as persisted data.
    await panel.getByLabel('Human input intent').selectOption('directive');
    await expect(panel.getByLabel('Directive environment scope')).toHaveValue('current');
    const history = panel.getByRole('region', {name: 'Role directive history', exact: true});
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText('does not apply to the current environment');
    await expect(history.locator(`article[data-directive-id="${second.id}"]`)).toContainText('All working environments in this organization');

    await page.reload();
    await connect(page);
    await page.getByLabel('Select workspace').selectOption(workspaces[1].id);
    await page.getByRole('button', {name: 'Agent', exact: true}).click();
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText(workspaces[0].id);
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText('does not apply to the current environment');
    const snapshot = await (await page.request.get(`/api/organizations/${org.id}/snapshot`, {headers})).json();
    expect(snapshot.directives).toHaveLength(2);
    expect(snapshot.agents).toEqual([]);
    expect(snapshot.tasks).toEqual([]);
    await page.setViewportSize({width: 390, height: 844});
    await history.locator(`article[data-directive-id="${first.id}"]`).scrollIntoViewIfNeeded();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({path: testInfo.outputPath('directive-scope-mobile.png')});
    expect(errors).toEqual([]);
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test('when a legacy response lacks scope, show unknown instead of passing the missing field off as an all-environment directive', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-unknown-'));
  try {
    await page.goto('/');
    await connect(page);
    const {org, role} = await seed(page, root);
    const input = await post(page, `/organizations/${org.id}/intake`, {
      content: 'Old response scope requires verification', request_id: 'legacy-response', intent: 'directive', role_id: role.id,
    });
    // Only simulates fields missing from a legacy transport; the database and directive sources are still saved by the real API.
    await page.route(`**/api/organizations/${org.id}/snapshot`, async route => {
      const response = await route.fetch();
      const snapshot = await response.json();
      for (const directive of snapshot.directives) {
        if (directive.id === input.id) delete directive.workspace_id;
      }
      await route.fulfill({response, json: snapshot});
    });
    const panel = page.getByRole('region', {name: 'Organization and assignments', exact: true});
    await panel.getByRole('button', {name: 'Refresh organization status', exact: true}).click();
    const article = panel.getByRole('region', {name: 'Role directive history', exact: true}).locator(`article[data-directive-id="${input.id}"]`);
    await expect(article).toContainText('Unknown: scope absent from this response');
    await expect(article).not.toContainText('All working environments in this organization');
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});
