import { defineConfig } from '@playwright/test';
import config from './playwright.config';

const servers = config.webServer as Array<{command:string;url:string;reuseExistingServer:boolean;timeout:number;env?:Record<string,string>}>;
export default defineConfig({
  ...config,
  testMatch: ['organization.spec.ts','organization_graph.spec.ts'],
  webServer: [{...servers[0],command:`${process.env.PRAXISMESH_TEST_PYTHON??'python3'} tests/organization_backend.py`},servers[1]],
});
