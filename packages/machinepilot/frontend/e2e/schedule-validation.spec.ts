import { test, expect } from '@playwright/test'

test.beforeAll(async ({ request }) => {
  expect(process.env.MACH_TEST_HOME).toBeTruthy()
  const settings = await (await request.get('/api/settings')).json()
  expect(settings.paths.config).toBe(process.env.MACH_TEST_HOME + '/config')
})

test('无效 Cron 显示具体字段，原向导修正后登记为禁用资源', async ({ page, request }) => {
  const id = 'schedule-' + Date.now()
  const errors: string[] = []
  page.on('pageerror', error => errors.push(error.message))
  await page.goto('/#resources')
  await page.getByRole('button', { name: '添加资源', exact: true }).first().click()
  await page.getByLabel('资源标识').fill(id)
  await page.getByLabel('名称', { exact: true }).fill('调度校验测试 ' + id)
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByLabel('调度 owner').selectOption('daemon')
  await page.getByLabel('触发方式').selectOption('cron')
  await page.getByLabel('Cron（五字段）').fill('61 * * * *')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '登记禁用资源', exact: true }).click()
  await expect(page.getByRole('alert')).toContainText('body.resource.schedule')
  await expect(page.getByRole('alert')).toContainText('Cron')
  const resources = (await (await request.get('/api/resources')).json()).resources
  expect(resources.some((value: { id: string }) => value.id === id)).toBe(false)
  await page.getByRole('button', { name: '上一步', exact: true }).click()
  await page.getByLabel('Cron（五字段）').fill('0 3 * * sun')
  await page.getByRole('button', { name: '下一步', exact: true }).click()
  await page.getByRole('button', { name: '登记禁用资源', exact: true }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  const registered = (await (await request.get('/api/resources')).json()).resources.find((value: { id: string }) => value.id === id)
  expect(registered.enabled).toBe(false)
  expect(registered.schedule.cron).toBe('0 3 * * sun')
  expect(registered.schedule.owner).toBe('daemon')
  expect(errors).toEqual([])
})
