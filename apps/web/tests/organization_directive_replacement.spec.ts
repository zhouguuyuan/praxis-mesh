import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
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

async function seed(page: Page, root: string, withTargets = false) {
  const workspace = await post(page, '/workspaces', {path: root, kind: 'persistent'});
  const org = await post(page, '/organizations', {name: 'Directive replacement browser acceptance', workspace_id: workspace.id});
  const role = await post(page, `/organizations/${org.id}/roles`, {name: 'Continuous delivery'});
  const inputs = [];
  for (const [key, content] of [['old', 'Old rule: retain only necessary process'], ['new', 'New rule: retain necessary process and actual evidence']]) {
    inputs.push(await post(page, `/organizations/${org.id}/intake`, {
      content, request_id: key, intent: 'directive', role_id: role.id, workspace_id: workspace.id,
    }));
  }
  let targeted;
  if (withTargets) {
    const otherRole = await post(page, `/organizations/${org.id}/roles`, {name: 'Supporting verification'});
    targeted = await post(page, `/organizations/${org.id}/intake`, {
      content: 'Two explicit responsibilities verify separately without organization-wide broadcast', request_id: 'targeted', intent: 'directive',
      workspace_id: workspace.id,
      targets: [{role_id: role.id, content: 'Continuous delivery retains evidence'}, {role_id: otherRole.id, content: 'Supporting verification source'}],
    });
  }
  await page.getByRole('button', {name: 'Refresh data', exact: true}).click();
  await page.getByLabel('Select workspace').selectOption(workspace.id);
  await page.getByRole('button', {name: 'Agent', exact: true}).click();
  await page.getByRole('region', {name: 'Organization and assignments', exact: true}).getByRole('button', {name: /^Continuous delivery/}).click();
  return {workspace, org, previous: inputs[0], successor: inputs[1], targeted};
}

test('a human explicitly selects the old directive and saves the replacement; the earlier original text remains traceable after reload', async ({page}, testInfo) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-replacement-'));
  try {
    await page.goto('/');
    await connect(page);
    const {workspace, org, previous, successor, targeted} = await seed(page, root, true);
    const panel = page.getByRole('region', {name: 'Organization and assignments', exact: true});
    const history = panel.getByRole('region', {name: 'Role directive history', exact: true});
    const article = history.locator(`article[data-directive-id="${successor.id}"]`);
    await article.getByText('Use this directive to supersede an old directive', {exact: true}).click();
    const confirm = article.getByRole('button', {name: 'Confirm superseding selected old directive', exact: true});
    await expect(confirm).toBeDisabled();
    const choices = article.getByLabel('Active directive to supersede');
    await expect(choices.locator(`option[value="${targeted.id}"]`)).toContainText('Multiple explicit responsibilities');
    await choices.selectOption(targeted.id);
    const preview = article.getByRole('region', {name: 'Preview directive to supersede'});
    await expect(preview).toContainText('Continuous delivery retains evidence');
    await expect(preview).toContainText('Supporting verification source');
    await expect(preview).toContainText(workspace.id);
    await choices.selectOption(previous.id);
    await expect(article.getByRole('region', {name: 'Preview directive to supersede'})).toContainText(previous.content);
    await page.setViewportSize({width: 390, height: 844});
    await confirm.scrollIntoViewIfNeeded();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({path: testInfo.outputPath('directive-replacement-mobile.png')});
    const pending = page.waitForResponse(response => response.url().endsWith(`/directives/${previous.id}/override`) && response.request().method() === 'POST');
    await confirm.click();
    const response = await pending;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON()).toEqual({replacement_id: successor.id});
    await article.getByText('View superseded predecessor directive', {exact: true}).click();
    await expect(article.getByText(previous.content, {exact: true})).toBeVisible();
    await expect(history.locator(`article[data-directive-id="${previous.id}"]`)).toContainText('Revoked');
    const snapshot = await (await page.request.get(`/api/organizations/${org.id}/snapshot`, {headers})).json();
    expect(snapshot.directives.find((item: {id:string}) => item.id === successor.id).supersedes).toBe(previous.id);
    expect(snapshot.directives.find((item: {id:string}) => item.id === previous.id).status).toBe('revoked');
    expect(snapshot.tasks).toEqual([]);
    expect(snapshot.agents).toEqual([]);

    await page.setViewportSize({width: 1280, height: 900});
    await page.reload();
    await connect(page);
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button', {name: 'Agent', exact: true}).click();
    await article.getByText('View superseded predecessor directive', {exact: true}).click();
    await expect(article.getByText(previous.content, {exact: true})).toBeVisible();
    await expect(article.getByText(previous.id, {exact: true})).toBeVisible();
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test('when the new directive is already revoked, the replacement request is actually rejected without automatic retry or falsely reporting the old directive invalidated', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-rejected-'));
  try {
    await page.goto('/');
    await connect(page);
    const {org, previous, successor} = await seed(page, root);
    const panel = page.getByRole('region', {name: 'Organization and assignments', exact: true});
    const article = panel.getByRole('region', {name: 'Role directive history', exact: true}).locator(`article[data-directive-id="${successor.id}"]`);
    await article.getByText('Use this directive to supersede an old directive', {exact: true}).click();
    await article.getByLabel('Active directive to supersede').selectOption(previous.id);
    // Simulates another human entry revoking the new directive after the snapshot was read; the server must re-verify instead of trusting the stale UI.
    await post(page, `/directives/${successor.id}/override`, {});
    let writes = 0;
    page.on('request', request => {
      if (request.url().endsWith(`/directives/${previous.id}/override`) && request.method() === 'POST') writes++;
    });
    const pending = page.waitForResponse(response => response.url().endsWith(`/directives/${previous.id}/override`) && response.request().method() === 'POST');
    await article.getByRole('button', {name: 'Confirm superseding selected old directive', exact: true}).click();
    expect((await pending).status()).toBe(400);
    await expect(article.getByRole('alert')).toContainText('no automatic retry');
    await expect(article.getByText('Recorded replacement of old directive', {exact: false})).toHaveCount(0);
    expect(writes).toBe(1);
    const snapshot = await (await page.request.get(`/api/organizations/${org.id}/snapshot`, {headers})).json();
    expect(snapshot.directives.find((item: {id:string}) => item.id === previous.id).status).toBe('active');
    expect(snapshot.directives.find((item: {id:string}) => item.id === successor.id).supersedes).toBeNull();
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});
