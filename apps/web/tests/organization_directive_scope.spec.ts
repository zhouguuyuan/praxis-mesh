import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, mkdir, rm } from 'node:fs/promises';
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

async function seed(page: Page, root: string) {
  const paths = [join(root, 'first'), join(root, 'second')];
  for (const path of paths) await mkdir(path);
  const workspaces = [];
  for (const path of paths) workspaces.push(await post(page, '/workspaces', {path, kind: 'persistent'}));
  const org = await post(page, '/organizations', {name: '指令环境浏览器验收', workspace_id: workspaces[0].id});
  await post(page, `/organizations/${org.id}/workspaces`, {workspace_id: workspaces[1].id});
  const role = await post(page, `/organizations/${org.id}/roles`, {name: '持续研究'});
  await page.getByRole('button', {name: '刷新数据', exact: true}).click();
  await page.getByLabel('选择工作空间').selectOption(workspaces[0].id);
  await page.getByRole('button', {name: 'Agent', exact: true}).click();
  return {org, role, workspaces};
}

test('指令明确选择当前项目或跨环境，持久历史显示真实范围并在切换后重置', async ({page}, testInfo) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-scope-'));
  const errors: string[] = [];
  page.on('pageerror', error => errors.push(error.message));
  try {
    await page.goto('/');
    await connect(page);
    const {org, role, workspaces} = await seed(page, root);
    const panel = page.getByRole('region', {name: '组织与任职', exact: true});
    await panel.getByLabel('人类输入意图').selectOption('directive');
    await expect(panel.getByLabel('指令工作环境范围')).toHaveValue('current');
    await panel.getByLabel('原始内容', {exact: true}).fill('仅当前环境使用的数据约束');
    const sent = page.waitForResponse(response => response.url().endsWith('/interact') && response.request().method() === 'POST');
    await panel.getByRole('button', {name: '保存并交给此职责', exact: true}).click();
    const first = await (await sent).json();
    expect(first.workspace_id).toBe(workspaces[0].id);
    expect(first.role_id).toBe(role.id);
    await expect(panel.getByRole('status').getByRole('region', {name: '已保存的指令范围'})).toContainText(workspaces[0].id);

    await panel.getByLabel('指令工作环境范围').selectOption('organization');
    await panel.getByLabel('原始内容', {exact: true}).fill('同一职责跨环境保留真实错误');
    const secondSent = page.waitForResponse(response => response.url().endsWith('/interact') && response.request().method() === 'POST');
    await panel.getByRole('button', {name: '保存并交给此职责', exact: true}).click();
    const second = await (await secondSent).json();
    expect(second.workspace_id).toBeNull();
    expect(second.role_id).toBe(role.id);
    await expect(panel.getByRole('status').getByRole('region', {name: '已保存的指令范围'})).toContainText('同组织全部工作环境');
    await expect(panel.getByLabel('指令工作环境范围')).toHaveValue('current');

    await panel.getByLabel('指令工作环境范围').selectOption('organization');
    await page.getByLabel('选择工作空间').selectOption(workspaces[1].id);
    // App 切换 Workspace 会重建工作台；重新选择意图，不把旧表单状态当持久数据。
    await panel.getByLabel('人类输入意图').selectOption('directive');
    await expect(panel.getByLabel('指令工作环境范围')).toHaveValue('current');
    const history = panel.getByRole('region', {name: '角色历史指令', exact: true});
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText('不适用于当前工作环境');
    await expect(history.locator(`article[data-directive-id="${second.id}"]`)).toContainText('同组织全部工作环境');

    await page.reload();
    await connect(page);
    await page.getByLabel('选择工作空间').selectOption(workspaces[1].id);
    await page.getByRole('button', {name: 'Agent', exact: true}).click();
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText(workspaces[0].id);
    await expect(history.locator(`article[data-directive-id="${first.id}"]`)).toContainText('不适用于当前工作环境');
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

test('旧版响应缺失范围时显示未知，不将缺失字段冒充全环境指令', async ({page}) => {
  const root = await mkdtemp(join(tmpdir(), 'praxismesh-directive-unknown-'));
  try {
    await page.goto('/');
    await connect(page);
    const {org, role} = await seed(page, root);
    const input = await post(page, `/organizations/${org.id}/intake`, {
      content: '旧响应范围需核对', request_id: 'legacy-response', intent: 'directive', role_id: role.id,
    });
    // 仅模拟旧版传输缺失字段；数据库与指令来源仍由真实 API 保存。
    await page.route(`**/api/organizations/${org.id}/snapshot`, async route => {
      const response = await route.fetch();
      const snapshot = await response.json();
      for (const directive of snapshot.directives) {
        if (directive.id === input.id) delete directive.workspace_id;
      }
      await route.fulfill({response, json: snapshot});
    });
    const panel = page.getByRole('region', {name: '组织与任职', exact: true});
    await panel.getByRole('button', {name: '刷新组织状态', exact: true}).click();
    const article = panel.getByRole('region', {name: '角色历史指令', exact: true}).locator(`article[data-directive-id="${input.id}"]`);
    await expect(article).toContainText('未知：此响应未提供范围');
    await expect(article).not.toContainText('同组织全部工作环境');
  } finally {
    await rm(root, {recursive: true, force: true});
  }
});
