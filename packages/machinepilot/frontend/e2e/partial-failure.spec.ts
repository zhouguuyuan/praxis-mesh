import { test, expect } from '@playwright/test'
import { readFile, writeFile, unlink, mkdir } from 'node:fs/promises'

test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
})

test('运行时接口失败不阻断其他页面，修复后无需重载浏览器', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  let failing = true
  await page.route('**/api/runtimes', route => failing
    ? route.fulfill({ status: 400, json: { error: '测试配置不可用' } })
    : route.continue())
  await page.goto('/#resources')
  await expect(page.getByRole('alert')).toContainText('运行时读取失败：测试配置不可用')
  await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
  await page.getByRole('link', { name: /^设置\s*Settings$/ }).click()
  await expect(page.getByRole('button', { name: '保存设置', exact: true })).toBeVisible()
  await page.getByRole('link', { name: /^运行时\s*Runtimes$/ }).click()
  await expect(page.getByRole('heading', { name: '运行时数据暂不可用', exact: true })).toBeVisible()
  await expect(page.getByRole('textbox', { name: '配置 JSON', exact: true })).toHaveCount(0)
  failing = false
  await page.getByRole('button', { name: '重新读取', exact: true }).click()
  await expect(page.getByRole('textbox', { name: '配置 JSON', exact: true })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(errors).toEqual([])
})

test('刷新失败不保留可操作的旧设置，资源页仍可访问', async ({ page }) => {
  let failing = false
  await page.route('**/api/settings', route => failing
    ? route.fulfill({ status: 400, json: { error: '测试设置读取失败' } })
    : route.continue())
  await page.goto('/#settings')
  await expect(page.getByRole('button', { name: '保存设置', exact: true })).toBeVisible()
  failing = true
  await page.getByRole('button', { name: '刷新数据', exact: true }).click()
  await expect(page.getByRole('heading', { name: '设置数据暂不可用', exact: true })).toBeVisible()
  await expect(page.getByRole('button', { name: '保存设置', exact: true })).toHaveCount(0)
  await page.getByRole('link', { name: /^资源\s*Resources$/ }).click()
  await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
  await page.screenshot({ path: '../.work/optimization-partial-failure.png', fullPage: true })
})

test('较慢的旧刷新不能覆盖较新的资源结果', async ({ page }) => {
  let calls = 0
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  let finished!: () => void
  const handled = new Promise<void>(resolve => { finished = resolve })
  const fixture = (name: string) => ({
    resources: [{ id: 'refresh-fixture', name, plugin: 'smart-health', path: null,
      enabled: false, schedule: { owner: 'manual' } }],
  })
  await page.route('**/api/resources', async route => {
    calls++
    if (calls === 1) return route.continue()
    if (calls === 2) {
      await delayed
      try { await route.fulfill({ json: fixture('旧刷新测试数据') }) } finally { finished() }
      return
    }
    return route.fulfill({ json: fixture('最新刷新测试数据') })
  })
  await page.goto('/#resources')
  const refresh = page.getByRole('button', { name: '刷新数据', exact: true })
  await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
  await refresh.click()
  await expect.poll(() => calls).toBe(2)
  await refresh.click()
  await expect(page.getByRole('button').filter({ hasText: '最新刷新测试数据' })).toBeVisible()
  release()
  await handled
  await expect(page.getByRole('button').filter({ hasText: '最新刷新测试数据' })).toBeVisible()
  await expect(page.getByRole('button').filter({ hasText: '旧刷新测试数据' })).toHaveCount(0)
})

test('真实设置文件损坏只阻断设置页，修复后刷新即恢复', async ({ page }) => {
  await mkdir(process.env.MACH_TEST_HOME + '/config', { recursive: true })
  const path = process.env.MACH_TEST_HOME + '/config/settings.yaml'
  let original: Buffer | undefined
  try { original = await readFile(path) } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  try {
    await writeFile(path, 'null\n')
    await page.goto('/#settings')
    await expect(page.getByRole('alert')).toContainText('设置读取失败：参数不符合 Schema')
    await expect(page.getByRole('heading', { name: '设置数据暂不可用', exact: true })).toBeVisible()
    await expect(page.getByRole('button', { name: '保存设置', exact: true })).toHaveCount(0)
    await page.getByRole('link', { name: /^资源\s*Resources$/ }).click()
    await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
    await writeFile(path, JSON.stringify({ theme: 'dark', notifications: false, locale: 'zh-CN' }))
    await page.getByRole('button', { name: '刷新数据', exact: true }).click()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await page.getByRole('link', { name: /^设置\s*Settings$/ }).click()
    await expect(page.getByRole('button', { name: '保存设置', exact: true })).toBeVisible()
    await expect(page.locator('html')).toHaveAttribute('data-theme', 'dark')
    expect(errors).toEqual([])
  } finally {
    if (original === undefined) await unlink(path)
    else await writeFile(path, original)
  }
})
