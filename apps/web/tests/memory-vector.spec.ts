// Real browser → authenticated API → Qdrant local persistent index; synthetic 2-D encoding, no model calls.
import {test,expect} from '@playwright/test';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

test('after explicitly indexing a single record it can be recalled across languages; updates require re-indexing',async({page},testInfo)=>{
  test.skip(process.env.PRAXISMESH_TEST_CONTEXT_INDEX!=='1','Requires explicitly starting the standalone Qdrant browser fixture; models are not installed or loaded automatically');
  const root=await mkdtemp(join(tmpdir(),'praxismesh-vector-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try{
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    const response=await page.request.post(`/api/workspaces/${workspace.id}/memory`,{headers,data:{content:'Keep access tokens out of version control.',source:'fixture:browser-vector'}});
    expect(response.status()).toBe(201);
    const record=await response.json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Memory',exact:true}).click();
    const panel=page.getByRole('region',{name:'Workspace memory management'});
    const search=async(query:string)=>{
      await panel.getByLabel('Memory search query').fill(query);
      await panel.getByRole('button',{name:'Search',exact:true}).click();
    };
    await search('tokens');
    const item=panel.getByRole('article',{name:`Memory record ${record.id}`});
    await expect(item).toBeVisible();
    await expect(panel.getByText(/Local semantic search is available/)).toBeVisible();
    await item.getByRole('button',{name:'Build semantic index',exact:true}).click();
    await expect(panel.getByRole('status')).toContainText('Built a local semantic index for the selected memories');
    // Preserve cross-language inputs so lexical search cannot mask stale-vector exclusion.
    await search('如何管理访问密钥');
    await expect(item).toContainText('Keep access tokens');
    // Non-lexical retrieval yields a real match; results remain reference data.
    await expect(item).toContainText('Reference data only');
    const changed=await page.request.patch(`/api/workspaces/${workspace.id}/memory/${record.id}`,{headers,data:{content:'Updated access token policy.'}});
    expect(changed.status()).toBe(200);
    await expect(item).toHaveCount(0); // After SSE refresh, the old vector version is excluded.
    await search('Updated');
    await expect(item).toBeVisible();
    const indexed=page.waitForResponse(response=>new URL(response.url()).pathname.endsWith('/memory/index'));
    await item.getByRole('button',{name:'Build semantic index',exact:true}).click();
    expect((await indexed).status()).toBe(200);
    await search('新的密钥管理规则');
    await expect(item).toContainText('Updated access token policy.');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('memory-vector-phone.png'),fullPage:true});
  }finally{
    await rm(root,{recursive:true,force:true});
  }
});
