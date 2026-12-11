import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir: './tests',
  workers: 1,
  retries: 0,
  timeout: 30_000,
  forbidOnly: true,
  use: {
    baseURL: 'http://127.0.0.1:4173',
    browserName: 'chromium',
    launchOptions: process.env.PRAXISMESH_BROWSER_EXECUTABLE
      ? {executablePath: process.env.PRAXISMESH_BROWSER_EXECUTABLE} : {},
    trace: 'retain-on-failure',
  },
  webServer: [{
    command: `${process.env.PRAXISMESH_TEST_PYTHON ?? 'python3'} tests/api_backend.py`,
    url: 'http://127.0.0.1:58765/api/capabilities',
    reuseExistingServer: false,
    timeout: 20_000,
  }, {
    command: 'npm run dev -- --port 4173',
    env: {PRAXISMESH_API_TARGET:'http://127.0.0.1:58765'},
    url: 'http://127.0.0.1:4173',
    reuseExistingServer: false,
    timeout: 20_000,
  }],
});
