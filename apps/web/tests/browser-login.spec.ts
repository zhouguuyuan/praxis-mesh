import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const FIXTURE_BEARER = 'browser-integration-test-only';
const WORKBENCH_HEADER = {'X-PraxisMesh-Workbench': '1'};

async function waitForWorkspaces(page: Page) {
  const response = await page.waitForResponse(response => {
    const url = new URL(response.url());
    return response.request().method() === 'GET' && url.pathname === '/api/workspaces';
  });
  expect(response.status()).toBe(200);
}

test('the local launcher link is exchanged for an HttpOnly session, supporting sign-out and single ticket', async ({browser, request, baseURL}) => {
  const launchResponse = await request.post('/api/auth/launch', {
    headers: {
      ...WORKBENCH_HEADER,
      Authorization: `Bearer ${FIXTURE_BEARER}`,
      Origin: baseURL!,
    },
  });
  expect(launchResponse.status()).toBe(200);
  const launch = await launchResponse.json() as {path: string; expires_in: number};
  expect(launch.expires_in).toBe(60);
  const launchUrl = new URL(launch.path, baseURL);
  const ticket = new URLSearchParams(launchUrl.hash.slice(1)).get('praxismesh-login');
  expect(launchUrl.hash).toMatch(/^#praxismesh-login=/);
  expect(ticket).toBeTruthy();

  const context = await browser.newContext({baseURL});
  const page = await context.newPage();
  try {
    const firstBusinessRequest = waitForWorkspaces(page);
    await page.goto(launchUrl.toString());
    await firstBusinessRequest;
    expect(new URL(page.url()).hash).toBe('');
    expect(page.url()).not.toContain(ticket!);
    await expect(page.getByText('Local platform connected', {exact: true})).toBeVisible();

    const stored = await page.evaluate(() => ({
      local: Object.fromEntries(Object.entries(localStorage)),
      session: Object.fromEntries(Object.entries(sessionStorage)),
    }));
    expect(JSON.stringify(stored)).not.toContain(FIXTURE_BEARER);
    expect(JSON.stringify(stored)).not.toContain(ticket!);
    const cookies = await context.cookies();
    expect(cookies.some(cookie => cookie.httpOnly && cookie.sameSite === 'Strict')).toBe(true);

    const separation = await page.evaluate(async () => {
      const stored = JSON.parse(sessionStorage.getItem('praxismesh-workbench-session')!);
      const cookieOnly = await fetch('/api/workspaces', {headers: {'X-PraxisMesh-Workbench': '1'}});
      const nonceOnly = await fetch('/api/workspaces', {credentials: 'omit', headers: {
        'X-PraxisMesh-Workbench': '1', 'X-PraxisMesh-Session': stored.value,
      }});
      return [cookieOnly.status, nonceOnly.status];
    });
    expect(separation).toEqual([401, 401]);

    const reloadBusinessRequest = waitForWorkspaces(page);
    await page.reload();
    await reloadBusinessRequest;
    expect(new URL(page.url()).hash).toBe('');
    await expect(page.getByText('Local platform connected', {exact: true})).toBeVisible();

    const anonymousContext = await browser.newContext({baseURL});
    const anonymousPage = await anonymousContext.newPage();
    try {
      const anonymousBusinessRequest = anonymousPage.waitForResponse(response => {
        const url = new URL(response.url());
        return response.request().method() === 'GET' && url.pathname === '/api/workspaces';
      });
      await anonymousPage.goto('/');
      expect((await anonymousBusinessRequest).status()).toBe(401);
      await expect(anonymousPage.getByRole('alert')).toContainText('local launcher');
    } finally {
      await anonymousContext.close();
    }

    await page.getByRole('button', {name: 'Settings', exact: true}).click();
    const logoutResponse = page.waitForResponse(response => {
      const url = new URL(response.url());
      return response.request().method() === 'POST' && url.pathname === '/api/auth/logout';
    });
    await page.getByRole('button', {name: 'Sign out of this page', exact: true}).click();
    expect((await logoutResponse).status()).toBe(200);

    await expect.poll(async () => (await context.cookies()).length).toBe(0);
    const loggedOutRequest = page.waitForResponse(response => new URL(response.url()).pathname === '/api/workspaces');
    await page.reload();
    expect((await loggedOutRequest).status()).toBe(401);
    expect(await page.evaluate(() => sessionStorage.getItem('praxismesh-workbench-session'))).toBeNull();

    const reusedTicket = await page.evaluate(async (value) => {
      const response = await fetch('/api/auth/exchange', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-PraxisMesh-Workbench': '1'},
        credentials: 'same-origin',
        body: JSON.stringify({ticket: value}),
      });
      return response.status;
    }, ticket);
    expect(reusedTicket).toBe(401);
  } finally {
    await context.close();
  }
});
