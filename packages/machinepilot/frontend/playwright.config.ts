import { defineConfig } from '@playwright/test'
export default defineConfig({
  testDir: './e2e', outputDir: '../.work/playwright', workers: 1,
  timeout: 60000, retries: 0, reporter: 'list',
  use: { baseURL: process.env.MACH_TEST_URL ?? 'http://127.0.0.1:18787', browserName: 'chromium', headless: true, viewport: { width: 1440, height: 1080 } },
})
