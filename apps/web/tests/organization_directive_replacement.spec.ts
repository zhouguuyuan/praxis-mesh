import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers = {Authorization: 'Bearer browser-integration-test-only'};

async function connect(page: Page) {
  await page.getByRole('button', {name: '设置', exact: true}).click();
  await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
  await page.getByRole('button', {name: '应用当前页面连接', exact: true}).click();
}

async function post(page: Page, path: string, data: unknown) {
  const response = await page.request.post(`/api${path}`, {headers, data});
  expect(response.ok(), await response.text()).toBe(true);
  return response.json();
}

async function seed(page: Page, root: string, withTargets = false) {
  const workspace = await post(page, '/workspaces', {path: root, kind: 'persistent'});
  const org = await post(page, '/organizations', {name: '指令替代浏览器验收', workspace_id: workspace.id});
  const role = await post(page, `/organizations/${org.id}/roles`, {name: '持续交付'});
  const inputs = [];
  for (const [key, content] of [['old', '旧规则：只保留必要过程'], ['new', '新规则：保留必要过程和实际证据']]) {
    inputs.push(await post(page, `/organizations/${org.id}/intake`, {
      content, request_id: key, intent: 'directive', role_id: role.id, workspace_id: workspace.id,
    }));
  }
  let targeted;
  if (withTargets) {
    const otherRole = await post(page, `/organizations/${org.id}/roles`, {name: '辅助核实'});
    targeted = await post(page, `/organizations/${org.id}/intake`, {
      content: '两个明确职责分别核实，不向整个组织广播', request_id: 'targeted', intent: 'directive',
      workspace_id: workspace.id,
      targets: [{role_id: role.id, content: '持续交付保存证据'}, {role_id: otherRole.id, content: '辅助核实来源'}],
    });
  }
  await page.getByRole('button', {name: '刷新数据', exact: true}).click();
  await page.getByLabel('选择工作空间').selectOption(workspace.id);
  await page.getByRole('button', {name: 'Agent', exact: true}).click();
  await page.getByRole('region', {name: '组织与任职', exact: true}).getByRole('button', {name: /^持续交付/}).click();
  return {workspace, org, previous: inputs[0], successor: inputs[1], targeted};
}

test('人类明确选择旧指令并保存替代关系，前序原文在重载后仍可追溯', async ({page}, testInfo) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-replacement-'));
  try {
    await page.goto('/');
    await connect(page);
    const {workspace, org, previous, successor, targeted} = await seed(page, root, true);
    const panel = page.getByRole('region', {name: '组织与任职', exact: true});
    const history = panel.getByRole('region', {name: '角色历史指令', exact: true});
    const article = history.locator(`article[data-directive-id="${successor.id}"]`);
    await article.getByText('用此指令替代旧指令', {exact: true}).click();
    const confirm = article.getByRole('button', {name: '确认替代所选旧指令', exact: true});
    await expect(confirm).toBeDisabled();
    const choices = article.getByLabel('待替代的有效指令');
    await expect(choices.locator(`option[value="${targeted.id}"]`)).toContainText('多个明确职责');
    await choices.selectOption(targeted.id);
    const preview = article.getByRole('region', {name: '待替代指令预览'});
    await expect(preview).toContainText('持续交付保存证据');
    await expect(preview).toContainText('辅助核实来源');
    await expect(preview).toContainText(workspace.id);
    await choices.selectOption(previous.id);
    await expect(article.getByRole('region', {name: '待替代指令预览'})).toContainText(previous.content);
    await page.setViewportSize({width: 390, height: 844});
    await confirm.scrollIntoViewIfNeeded();
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth)).toBe(true);
    await page.screenshot({path: testInfo.outputPath('directive-replacement-mobile.png')});
    const pending = page.waitForResponse(response => response.url().endsWith(`/directives/${previous.id}/override`) && response.request().method() === 'POST');
    await confirm.click();
    const response = await pending;
    expect(response.status()).toBe(200);
    expect(response.request().postDataJSON()).toEqual({replacement_id: successor.id});
    await article.getByText('查看被替代的前序指令', {exact: true}).click();
    await expect(article.getByText(previous.content, {exact: true})).toBeVisible();
    await expect(history.locator(`article[data-directive-id="${previous.id}"]`)).toContainText('已撤销');
    const snapshot = await (await page.request.get(`/api/organizations/${org.id}/snapshot`, {headers})).json();
    expect(snapshot.directives.find((item: {id:string}) => item.id === successor.id).supersedes).toBe(previous.id);
    expect(snapshot.directives.find((item: {id:string}) => item.id === previous.id).status).toBe('revoked');
    expect(snapshot.tasks).toEqual([]);
    expect(snapshot.agents).toEqual([]);

    await page.setViewportSize({width: 1280, height: 900});
    await page.reload();
    await connect(page);
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button', {name: 'Agent', exact: true}).click();
    await article.getByText('查看被替代的前序指令', {exact: true}).click();
    await expect(article.getByText(previous.content, {exact: true})).toBeVisible();
    await expect(article.getByText(previous.id, {exact: true})).toBeVisible();
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});

test('新指令已被撤销时替代请求真实拒绝，不自动重试或伪报旧指令失效', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-rejected-'));
  try {
    await page.goto('/');
    await connect(page);
    const {org, previous, successor} = await seed(page, root);
    const panel = page.getByRole('region', {name: '组织与任职', exact: true});
    const article = panel.getByRole('region', {name: '角色历史指令', exact: true}).locator(`article[data-directive-id="${successor.id}"]`);
    await article.getByText('用此指令替代旧指令', {exact: true}).click();
    await article.getByLabel('待替代的有效指令').selectOption(previous.id);
    // 模拟另一人类入口在快照读取后撤销了新指令，服务端须重新核实而不是相信旧界面。
    await post(page, `/directives/${successor.id}/override`, {});
    let writes = 0;
    page.on('request', request => {
      if (request.url().endsWith(`/directives/${previous.id}/override`) && request.method() === 'POST') writes++;
    });
    const pending = page.waitForResponse(response => response.url().endsWith(`/directives/${previous.id}/override`) && response.request().method() === 'POST');
    await article.getByRole('button', {name: '确认替代所选旧指令', exact: true}).click();
    expect((await pending).status()).toBe(400);
    await expect(article.getByRole('alert')).toContainText('没有自动重试');
    await expect(article.getByText('已记录对旧指令', {exact: false})).toHaveCount(0);
    expect(writes).toBe(1);
    const snapshot = await (await page.request.get(`/api/organizations/${org.id}/snapshot`, {headers})).json();
    expect(snapshot.directives.find((item: {id:string}) => item.id === previous.id).status).toBe('active');
    expect(snapshot.directives.find((item: {id:string}) => item.id === successor.id).supersedes).toBeNull();
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});
