import { test, expect } from '@playwright/test'

test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
})

test('HTTP 错误不被 JSON 解析异常掩盖，修正响应后可恢复', async ({ page }) => {
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  let runtimeResponse: 'html-503' | 'text-200' | 'null-500' | 'valid' = 'html-503'
  await page.route('**/api/runtimes', async route => {
    if (route.request().method() !== 'GET' || runtimeResponse === 'valid') {
      await route.continue()
      return
    }
    if (runtimeResponse === 'html-503') {
      await route.fulfill({ status: 503, contentType: 'text/html', body: '<html>fixture-sensitive-marker</html>' })
    } else if (runtimeResponse === 'text-200') {
      await route.fulfill({ status: 200, contentType: 'text/plain', body: 'fixture-sensitive-marker' })
    } else {
      await route.fulfill({ status: 500, json: null })
    }
  })

  await page.goto('/#runtimes')
  await expect(page.getByRole('alert')).toContainText('运行时读取失败：请求失败，HTTP 503')
  await expect(page.getByRole('alert')).toContainText('请检查服务状态并核对操作结果')
  await expect(page.locator('body')).not.toContainText('fixture-sensitive-marker')
  await expect(page.getByRole('heading', { name: '运行时数据暂不可用', exact: true })).toBeVisible()

  await page.getByRole('link', { name: /^设置\s*Settings$/ }).click()
  await expect(page.getByRole('button', { name: '保存设置', exact: true })).toBeVisible()

  runtimeResponse = 'text-200'
  await page.getByRole('link', { name: /^运行时\s*Runtimes$/ }).click()
  await page.getByRole('button', { name: '刷新数据', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('运行时读取失败：响应契约错误，HTTP 200')
  await expect(page.getByRole('alert')).toContainText('请检查服务日志并核对操作结果')
  await expect(page.locator('body')).not.toContainText('fixture-sensitive-marker')

  runtimeResponse = 'null-500'
  await page.getByRole('button', { name: '刷新数据', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('运行时读取失败：请求失败，HTTP 500')
  await expect(page.getByRole('alert')).not.toContainText('Cannot read properties')

  runtimeResponse = 'valid'
  await page.getByRole('button', { name: '刷新数据', exact: true }).click()
  await expect(page.getByRole('textbox', { name: '配置 JSON', exact: true })).toBeVisible()
  await expect(page.getByRole('alert')).toHaveCount(0)
  expect(errors).toEqual([])
})
