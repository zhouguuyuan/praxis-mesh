// Real browser → authenticated HTTP → ContextEngine / SQLite; no models or production data.
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('workspace memory creation, update, external refresh and confirmed invalidation',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-memory-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let invalidations=0;
  page.on('request',request=>{if(new URL(request.url()).pathname.endsWith('/invalidate'))invalidations++;});
  try{
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Memory',exact:true}).click();
    const panel=page.getByRole('region',{name:'Workspace memory management'});
    await panel.getByText('Write workspace memory',{exact:true}).click();
    await panel.getByLabel('Memory type',{exact:true}).selectOption('decision');
    await panel.getByLabel('Memory content',{exact:true}).fill('browser memory original sentinel');
    await panel.getByLabel('Memory source',{exact:true}).fill('fixture:browser-memory');
    const written=page.waitForResponse(response=>new URL(response.url()).pathname.endsWith('/memory')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'Write memory',exact:true}).click();
    const record=await (await written).json();
    expect(record.instruction_priority).toBe('data_only');
    await expect(panel.getByRole('status')).toContainText('Saved workspace memory');
    await panel.getByLabel('Memory search query').fill('sentinel');
    await panel.getByRole('button',{name:'Search',exact:true}).click();
    const item=panel.getByRole('article',{name:`Memory record ${record.id}`});
    await expect(item).toContainText('browser memory original sentinel');
    await expect(item).toContainText('Decision');
    await expect(panel.getByText('Using SQLite FTS5; the host has not enabled local semantic search.',{exact:true})).toBeVisible();
    await expect(item.getByRole('button',{name:'Build semantic index',exact:true})).toHaveCount(0);
    await item.getByRole('button',{name:'Edit memory',exact:true}).click();
    await item.getByLabel('Update content').fill('browser memory revised sentinel');
    await item.getByLabel('Update source').fill('fixture:browser-'+ 'x'.repeat(200));
    await item.getByRole('button',{name:'Save memory update',exact:true}).click();
    await expect(item).toContainText('browser memory revised sentinel');
    await expect(item.getByRole('button',{name:'Edit memory',exact:true})).toBeVisible();
    const changed=await page.request.patch(`/api/workspaces/${workspace.id}/memory/${record.id}`,{headers,data:{content:'browser memory external sentinel'}});
    expect(changed.status()).toBe(200);
    // External updates trigger no component mutation; a real SSE event must invalidate the search cache.
    await expect(item).toContainText('browser memory external sentinel');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('workspace-memory-phone.png'),fullPage:true});
    await item.getByRole('button',{name:'Invalidate record',exact:true}).click();
    await item.getByRole('button',{name:'Keep record',exact:true}).click();
    expect(invalidations).toBe(0);
    await item.getByRole('button',{name:'Invalidate record',exact:true}).click();
    await item.getByRole('button',{name:'Confirm invalidation',exact:true}).click();
    await expect(item).toHaveCount(0);
    await expect(panel.getByRole('status')).toContainText('original record is retained');
    expect(invalidations).toBe(1);
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks).toHaveLength(0);
  }finally{await rm(root,{recursive:true,force:true});}
});
