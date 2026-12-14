// Real snapshot consumption from a temporary API/SQLite; no network interception and no model calls.
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('the organization graph shows real assignments, vacancies and persisted messages without horizontal overflow on mobile',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-graph-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  async function post(path:string,data:unknown) {
    const response=await page.request.post(`/api${path}`,{headers,data});
    expect(response.status(),await response.text()).toBe(201);
    return response.json();
  }
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const workspace=await post('/workspaces',{path:root,kind:'persistent'});
    const org=await post('/organizations',{name:'Graph acceptance organization',workspace_id:workspace.id});
    const active=await post(`/organizations/${org.id}/roles`,{name:'Delivery responsibility',purpose:'Graph current-assignment acceptance'});
    const vacant=await post(`/organizations/${org.id}/roles`,{name:'Vacant collaboration responsibility',purpose:'Vacancy retains messages'});
    const old=await post(`/organizations/${org.id}/roles`,{name:'Expired responsibility',purpose:'Expired assignments must not appear active'});
    const agent=await post(`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'graph-fixture-runtime'});
    const expired=await post(`/agents/${agent.id}/appointments`,{role_id:old.id,ttl:0.001});
    await expect.poll(()=>Date.now()/1000).toBeGreaterThan(expired.expires_at);
    // A lease expiry also marks the agent lost; request a new assignment through the public recovery entry without bypassing lifecycle constraints.
    const recovered=await page.request.post(`/api/agents/${agent.id}/recover`,{headers});
    expect(recovered.status(),await recovered.text()).toBe(200);
    await post(`/agents/${agent.id}/appointments`,{role_id:active.id,ttl:300});
    const message=await post(`/organizations/${org.id}/messages`,{role_id:vacant.id,sender:'human',kind:'request',content:'Graph acceptance message retained by vacant responsibility'});
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await page.getByRole('button',{name:'Switch to light theme',exact:true}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme','light');
    const graph=page.getByRole('region',{name:'Organization interaction graph',exact:true});
    await expect(graph.locator('[data-node-kind="agent"]')).toHaveCount(1);
    await expect(graph.locator('[data-node-kind="role"]')).toHaveCount(3);
    await expect(graph.locator('[data-node-kind="sender"]')).toHaveCount(1);
    await expect(graph.locator(`[data-record-id="${vacant.id}"]`)).toContainText('vacancies 1');
    await expect(graph.locator(`[data-record-id="${old.id}"]`)).toContainText('Active assignments 0/1');
    await expect(graph.locator('.org-graph-edge-appointment')).toHaveCount(1);
    await expect(graph.locator('.org-graph-edge-reserved')).toHaveCount(0);
    await expect(graph.locator('.org-graph-edge-message')).toHaveCount(1);
    const messageEdge=graph.locator('.org-graph-edge-message');
    await messageEdge.focus();
    await messageEdge.press('Enter');
    await expect(graph.locator('.org-graph-detail')).toContainText(message.id);
    await expect(graph.locator('.org-graph-detail')).toContainText('Graph acceptance message retained by vacant responsibility');
    await expect(page.getByRole('table').filter({hasText:'Graph acceptance message retained by vacant responsibility'})).toBeVisible();
    await graph.locator('.react-flow__controls-fitview').click();
    await graph.screenshot({path:testInfo.outputPath('organization-graph-desktop.png')});
    await page.setViewportSize({width:390,height:844});
    await expect.poll(()=>graph.locator('.org-graph-canvas').evaluate(element=>element.clientWidth)).toBeLessThan(390);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await graph.screenshot({path:testInfo.outputPath('organization-graph-phone.png')});
    // Mobile navigation does not show the desktop theme button; return to desktop and use the normal entry instead of forcing a click on a hidden control.
    await page.setViewportSize({width:1280,height:900});
    await page.getByRole('button',{name:'Switch to dark theme',exact:true}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
    await graph.screenshot({path:testInfo.outputPath('organization-graph-dark.png')});
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
