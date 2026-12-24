import { test, expect } from '@playwright/test'
import { mkdir } from 'node:fs/promises'
import { resolve } from 'node:path'

// 这条测试会写入资源，必须连到明确的新隔离布局，绝不复用现役配置。
test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
  const resources = await (await request.get('/api/resources')).json()
  expect(resources.resources).toEqual([])
})

test('空安装引导到真实只读执行，不自动授予权限或启用调度', async ({ page, request }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '从一次只读健康检查开始' })).toBeVisible()
  await expect(page.getByRole('button', { name: '添加只读健康资源', exact: true })).toBeDisabled()
  const screenshots = resolve(process.env.MACH_SCREENSHOT_DIR ?? '../.work/onboarding-screenshots')
  await mkdir(screenshots, { recursive: true })
  await page.screenshot({ path: resolve(screenshots, 'console-onboarding.png'), fullPage: true })
  await page.setViewportSize({ width: 390, height: 844 })
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBeTruthy()
  await page.screenshot({ path: resolve(screenshots, 'console-mobile.png'), fullPage: true })
  await page.setViewportSize({ width: 1440, height: 1000 })
  await page.getByRole('button', { name: '启用健康插件', exact: true }).click()
  await expect(page.getByText('健康插件已启用', { exact: true })).toBeVisible()
  expect((await (await request.get('/api/resources')).json()).resources).toEqual([])
  await page.getByRole('button', { name: '添加只读健康资源', exact: true }).click()
  await expect(page.getByLabel('资源标识')).toHaveValue('host')
  await expect(page.getByLabel('名称', { exact: true })).toHaveValue('只读主机健康')
  for (let i = 0; i < 3; i++) await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '登记禁用资源', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const resource = (await (await request.get('/api/resources')).json()).resources[0]
  expect(resource.enabled).toBe(false)
  expect(resource.schedule.owner).toBe('manual')
  expect(resource.schedule.trigger).toBe('manual')
  expect(resource.runtimes).toEqual({})
  for (const [key, value] of Object.entries(resource.permissions)) {
    expect(value, key).toEqual(key.endsWith('_paths') ? [] : false)
  }
  expect((await (await request.get('/api/activity')).json()).activity).toEqual([])
  await expect(page.getByRole('heading', { level: 1, name: '资源', exact: true })).toBeVisible()
  await page.getByRole('button').filter({ hasText: '只读主机健康' }).click()
  await page.getByRole('button', { name: '探测', exact: true }).click()
  await expect(page.locator('.json-view')).toContainText('host-psutil')
  await page.getByRole('button', { name: '启用资源', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button').filter({ hasText: '只读主机健康' }).click()
  await page.getByRole('button', { name: '预览', exact: true }).click()
  await expect(page.getByRole('button', { name: '执行此计划', exact: true })).toBeEnabled()
  await page.getByRole('button', { name: '执行此计划', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: '任务已入队' })).toBeVisible()
  await page.getByRole('button', { name: '关闭', exact: true }).last().click()
  await page.getByRole('link', { name: /^活动\s*Activity$/ }).click()
  await expect(page.locator('tbody').getByText('成功', { exact: true })).toBeVisible({ timeout: 15000 })
  await page.getByRole('link', { name: /^总览\s*Overview$/ }).click()
  await expect(page.getByRole('heading', { name: '从一次只读健康检查开始' })).toHaveCount(0)
  expect(errors).toEqual([])
})
