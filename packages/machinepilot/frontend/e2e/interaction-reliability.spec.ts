import { test, expect } from '@playwright/test'

test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
})

test('慢速 Schema 不覆盖输入，切换插件忽略过期响应', async ({ page }) => {
  let releaseHealth!: () => void
  let releaseBackup!: () => void
  const health = new Promise<void>(resolve => { releaseHealth = resolve })
  const backup = new Promise<void>(resolve => { releaseBackup = resolve })
  await page.route('**/api/plugins/smart-health/schema', async route => {
    await health
    await route.fulfill({ json: { properties: { health_marker: { default: true } } } })
  })
  await page.route('**/api/plugins/smart-backup/schema', async route => {
    await backup
    await route.fulfill({ json: { properties: { backup_marker: { default: true } } } })
  })
  await page.route('**/api/plugins/smart-organizer/schema', route =>
    route.fulfill({ json: { properties: { rules: { default: [] } } } }))
  await page.goto('/#resources')
  await page.getByRole('button', { name: '添加资源', exact: true }).first().click()
  await page.getByLabel('资源标识').fill('schema-race')
  await page.getByLabel('名称', { exact: true }).fill('保留用户输入')
  releaseHealth()
  await expect(page.getByRole('button', { name: '下一步', exact: true })).toBeEnabled()
  await expect(page.getByLabel('资源标识')).toHaveValue('schema-race')
  await page.getByLabel('管理插件').selectOption('smart-backup')
  await expect(page.getByRole('button', { name: '下一步', exact: true })).toBeDisabled()
  await page.getByLabel('管理插件').selectOption('smart-organizer')
  await expect(page.getByRole('button', { name: '下一步', exact: true })).toBeEnabled()
  const completed = page.waitForResponse('**/api/plugins/smart-backup/schema')
  releaseBackup()
  await completed
  await expect(page.getByLabel('管理插件')).toHaveValue('smart-organizer')
  await expect(page.getByLabel('名称', { exact: true })).toHaveValue('保留用户输入')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(page.getByLabel('持久策略 JSON')).toHaveValue('{\n  "rules": []\n}')
})

test('Schema 加载失败时不允许用空策略继续登记', async ({ page }) => {
  await page.route('**/api/plugins/smart-health/schema', route =>
    route.fulfill({ status: 503, json: { error: 'Schema 暂不可用' } }))
  await page.goto('/#resources')
  await page.getByRole('button', { name: '添加资源', exact: true }).first().click()
  await expect(page.getByRole('alert')).toContainText('Schema 暂不可用')
  await expect(page.getByRole('button', { name: '下一步', exact: true })).toBeDisabled()
})

test('会话获取失败可手动重试，失效凭据不自动重放写入', async ({ page }) => {
  let sessions = 0
  let saves = 0
  await page.route('**/api/session', route => {
    sessions++
    return sessions === 1
      ? route.fulfill({ status: 503, json: { error: '临时不可用' } })
      : route.fulfill({ json: { csrf_token: 'session-' + sessions } })
  })
  await page.route('**/api/settings', route => {
    if (route.request().method() !== 'PUT') return route.continue()
    saves++
    return saves === 1
      ? route.fulfill({ status: 403, json: { error: '操作需要同源页面的 CSRF 凭据' } })
      : route.fulfill({ json: { status: 'success' } })
  })
  await page.goto('/#settings')
  const save = page.getByRole('button', { name: '保存设置', exact: true })
  await save.click()
  await expect(page.getByRole('alert')).toContainText('无法建立本地操作会话')
  expect(saves).toBe(0)
  await save.click()
  await expect(page.getByRole('alert')).toContainText('CSRF')
  expect(sessions).toBe(2)
  expect(saves).toBe(1)
  await save.click()
  await expect(page.getByRole('status').filter({ hasText: '界面设置已保存' })).toBeVisible()
  expect(sessions).toBe(3)
  expect(saves).toBe(2)
  await expect(page.getByRole('alert')).toHaveCount(0)
})

test('指数溢出不被静默改成 null，修正后只发送一次保存', async ({ page }) => {
  let sessions = 0
  const saves: unknown[] = []
  page.on('request', request => {
    if (new URL(request.url()).pathname === '/api/session') sessions++
  })
  await page.route('**/api/runtimes', route => {
    if (route.request().method() !== 'PUT') return route.continue()
    saves.push(route.request().postDataJSON())
    return route.fulfill({ json: { status: 'success' } })
  })
  await page.goto('/#runtimes')
  const editor = page.getByRole('textbox', { name: '配置 JSON', exact: true })
  const invalid = '{"runtimes":{"worker":{"kind":"external","argv":["/bin/false"],"config":{"budget":1e400}}},"providers":{}}'
  await editor.fill(invalid)
  await page.getByRole('button', { name: '保存配置', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('有限')
  await expect(editor).toHaveValue(invalid)
  expect(saves).toHaveLength(0)
  expect(sessions).toBe(0)
  await editor.fill(invalid.replace('1e400', '42'))
  await page.getByRole('button', { name: '保存配置', exact: true }).click()
  await expect(page.getByRole('status').filter({ hasText: 'Runtime 与 provider 配置已保存' })).toBeVisible()
  expect(saves).toEqual([{ runtimes: { worker: { kind: 'external', argv: ['/bin/false'], config: { budget: 42 } } }, providers: {} }])
  expect(sessions).toBe(1)
})

test('附加路径不能隐藏操作授权，切换插件清空旧路径', async ({ page }) => {
  await page.goto('/#resources')
  await page.getByRole('button', { name: '添加资源', exact: true }).first().click()
  await page.getByLabel('资源标识').fill('paths-check')
  await page.getByLabel('名称', { exact: true }).fill('路径授权边界')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  const paths = page.getByLabel('附加授权路径 JSON（根路径之外的读取 / 备份目标等）')
  await paths.fill('{"read_paths": [], "write": true}')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('操作权限请使用复选框')
  await expect(page.getByRole('checkbox', { name: '修改授权路径', exact: true })).not.toBeChecked()
  await paths.fill('{"write_paths": [42]}')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('字符串数组')
  await paths.fill('{"read_paths": ["/tmp/old-read"], "write_paths": ["/tmp/old-write"]}')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(page.locator('.json-view')).toContainText('/tmp/old-write')
  for (let i = 0; i < 3; i++) await page.getByRole('button', { name: '上一步', exact: true }).click()
  await page.getByLabel('管理插件').selectOption('smart-organizer')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(paths).toHaveValue('{"read_paths": [], "write_paths": []}')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await expect(page.locator('.json-view')).not.toContainText('/tmp/old-')
  await page.screenshot({ path: '../.work/optimization-console.png', fullPage: true })
})
