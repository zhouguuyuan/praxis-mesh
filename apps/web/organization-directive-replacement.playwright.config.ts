import { defineConfig } from '@playwright/test';
import organization from './organization.playwright.config';

export default defineConfig({
  ...organization,
  testMatch: ['organization_directive_replacement.spec.ts'],
  timeout: 45_000,
});
