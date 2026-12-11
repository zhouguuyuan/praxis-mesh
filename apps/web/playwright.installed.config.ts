import { defineConfig } from '@playwright/test';

export default defineConfig({
  testDir:'./tests',
  testMatch:'memory.spec.ts',
  workers:1,
  retries:0,
  timeout:30_000,
  forbidOnly:true,
  use:{
    baseURL:'http://127.0.0.1:58766',
    browserName:'chromium',
    launchOptions:process.env.PRAXISMESH_BROWSER_EXECUTABLE?{executablePath:process.env.PRAXISMESH_BROWSER_EXECUTABLE}:{},
    trace:'retain-on-failure',
  },
  webServer:{
    command:`${process.env.PRAXISMESH_TEST_PYTHON??'python3'} -I tests/installed_backend.py`,
    url:'http://127.0.0.1:58766/',
    reuseExistingServer:false,
    timeout:20_000,
  },
});
