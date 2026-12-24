import { test, expect } from '@playwright/test'

test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
})

test('运行时读取未结束时，资源和设置可用且写入不会被重放', async ({ page }) => {
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  let writes = 0
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  page.on('request', request => {
    if (request.url().endsWith('/api/settings') && request.method() === 'PUT') writes++
  })
  await page.route('**/api/runtimes', async route => {
    await delayed
    await route.fulfill({ json: { runtimes: {}, providers: {}, harnesses: [], probes: {} } })
  })
  try {
    await page.goto('/#resources')
    await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
    await page.getByRole('link', { name: /^运行时\s*Runtimes$/ }).click()
    await expect(page.getByRole('status')).toContainText('正在读取运行时数据')
    await expect(page.getByRole('heading', { name: '运行时数据暂不可用', exact: true })).toHaveCount(0)
    await page.getByRole('link', { name: /^设置\s*Settings$/ }).click()
    await page.getByRole('button', { name: '保存设置', exact: true }).click()
    await expect(page.getByRole('status').filter({ hasText: '界面设置已保存' })).toBeVisible()
    await expect(page.getByRole('button', { name: '保存设置', exact: true })).toBeVisible()
    expect(writes).toBe(1)
    expect(errors).toEqual([])
  } finally {
    release()
    await page.unrouteAll({ behavior: 'wait' })
  }
})

test('插件列表未就绪时只禁用添加动作，不阻断资源读取', async ({ page }) => {
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/plugins', async route => { await delayed; await route.continue() })
  try {
    await page.goto('/#resources')
    await expect(page.getByRole('textbox', { name: '搜索资源', exact: true })).toBeVisible()
    const add = page.getByRole('button', { name: '添加资源', exact: true }).first()
    await expect(add).toBeDisabled()
    release()
    await expect(add).toBeEnabled()
    await add.click()
    await expect(page.getByRole('button', { name: '下一步', exact: true })).toBeVisible()
  } finally {
    release()
    await page.unrouteAll({ behavior: 'wait' })
  }
})

test('总览轮询不重叠，手动刷新后旧采样不能覆盖新结果', async ({ page }) => {
  await page.clock.install()
  let calls = 0
  let release!: () => void
  let finished!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  const handled = new Promise<void>(resolve => { finished = resolve })
  await page.route('**/api/overview', async route => {
    const number = ++calls
    const value = await (await route.fetch()).json()
    if (number === 2) await delayed
    value.system.cpu_count = number === 2 ? 111 : 222
    try { await route.fulfill({ json: value }) } finally { if (number === 2) finished() }
  })
  try {
    await page.goto('/#overview')
    await expect(page.getByText('222 个逻辑核', { exact: true })).toBeVisible()
    await page.clock.fastForward(15000)
    await expect.poll(() => calls).toBe(2)
    await page.clock.fastForward(15000)
    expect(calls).toBe(2)
    await page.getByRole('button', { name: '刷新数据', exact: true }).click()
    await expect.poll(() => calls).toBe(3)
    await expect(page.getByText('222 个逻辑核', { exact: true })).toBeVisible()
    release()
    await handled
    await expect(page.getByText('111 个逻辑核', { exact: true })).toHaveCount(0)
    await expect(page.getByRole('alert')).toHaveCount(0)
  } finally {
    release()
    await page.unrouteAll({ behavior: 'wait' })
  }
})

test('新刷新取消旧读取，取消错误不覆盖最新结果', async ({ page }) => {
  await page.addInitScript(() => {
    const signals: AbortSignal[] = []
    Reflect.set(window, 'testRefreshSignals', signals)
    const fetch = window.fetch.bind(window)
    window.fetch = (input, init) => {
      if (String(input).endsWith('/api/runtimes') && init?.signal) signals.push(init.signal)
      return fetch(input, init)
    }
  })
  let calls = 0
  let release!: () => void
  const delayed = new Promise<void>(resolve => { release = resolve })
  await page.route('**/api/runtimes', async route => {
    if (++calls === 1) await delayed
    await route.fulfill({ json: { runtimes: {}, providers: {}, harnesses: [], probes: {} } })
  })
  try {
    await page.goto('/#resources')
    await expect.poll(() => calls).toBe(1)
    await page.getByRole('button', { name: '刷新数据', exact: true }).click()
    await expect(page.getByRole('button', { name: '添加资源', exact: true }).first()).toBeVisible()
    await expect.poll(() => page.evaluate(() =>
      Reflect.get(window, 'testRefreshSignals').map((signal: AbortSignal) => signal.aborted)
    )).toEqual([true, false])
    await page.getByRole('link', { name: /^运行时\s*Runtimes$/ }).click()
    await expect(page.getByRole('textbox', { name: '配置 JSON', exact: true })).toBeVisible()
    await expect(page.getByRole('alert')).toHaveCount(0)
  } finally {
    release()
    await page.unrouteAll({ behavior: 'wait' })
  }
})
