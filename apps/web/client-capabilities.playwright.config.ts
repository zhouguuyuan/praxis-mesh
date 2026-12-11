import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir:'./tests', testMatch:'client-capabilities.spec.ts',
  outputDir:'./test-results/client-capabilities', workers:1, retries:0, timeout:30_000, forbidOnly:true,
  use:{baseURL:'http://127.0.0.1:4188',browserName:'chromium',trace:'retain-on-failure',
    launchOptions:process.env.PRAXISMESH_BROWSER_EXECUTABLE?{executablePath:process.env.PRAXISMESH_BROWSER_EXECUTABLE}:{}},
  webServer:[{
    command:`${process.env.PRAXISMESH_TEST_PYTHON??'python3'} tests/client_capabilities_backend.py`,
    url:'http://127.0.0.1:58788/api/capabilities',reuseExistingServer:false,timeout:20_000,
  },{
    command:'npm run dev -- --port 4188 --strictPort',env:{PRAXISMESH_API_TARGET:'http://127.0.0.1:58788'},
    url:'http://127.0.0.1:4188',reuseExistingServer:false,timeout:20_000,
  }],
});
