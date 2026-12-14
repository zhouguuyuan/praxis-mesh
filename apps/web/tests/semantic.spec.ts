// Browser → HTTP → semantic_service → SDK → real synthetic-output subprocess; no models or production data.
import { test, expect } from '@playwright/test';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('explicit Sub/Super analysis, real Task/Run, semantic map regions and cache reuse',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-semantic-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let requests=0;
  page.on('request',request=>{if(new URL(request.url()).pathname.endsWith('/map/understand'))requests++;});
  try {
    for(const name of ['alpha','beta']){await mkdir(join(root,name));await writeFile(join(root,name,'main.py'),'def example():\n    return 1\n');}
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const response=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(response.status()).toBe(201);
    const workspace=await response.json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Project intelligence',exact:true}).click();
    const panel=page.getByRole('region',{name:'Headless project semantic analysis'});
    await panel.getByText('Configure this headless analysis',{exact:true}).click();
    await panel.getByLabel('Sub Runtime',{exact:true}).selectOption('browser-analysis-fixture');
    await panel.getByLabel('Super Runtime',{exact:true}).selectOption('browser-analysis-fixture');
    const execute=panel.getByRole('button',{name:'Start AI deep analysis',exact:true});
    await expect(execute).toBeDisabled();
    expect(requests).toBe(0);
    const confirmation=panel.getByLabel('I confirm handing the analysis context to the selected Runtime, which may send it to its external service and use quota');
    await confirmation.check();
    await execute.click();
    await expect(panel).toContainText('This analysis status:Complete');
    await panel.getByText('View analysis sources and execution records',{exact:true}).click();
    await expect(execute).toBeDisabled();
    await expect(panel).toContainText('actual model:Not reported');
    expect(requests).toBe(1);
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks).toHaveLength(3);
    expect(tasks.tasks.every((task:{status:string})=>task.status==='awaiting_acceptance')).toBe(true);
    for(const task of tasks.tasks){
      const runs=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
      expect(runs.runs).toHaveLength(1);expect(runs.runs[0].runtime).toBe('browser-analysis-fixture');
      expect(runs.runs[0].process_exit_code).toBe(0);
    }
    await page.getByRole('button',{name:'Semantic regions',exact:true}).click();
    await page.getByRole('button',{name:'Graph',exact:true}).click();
    await expect(page.locator('.react-flow__node')).toHaveCount(1);
    await expect(page.locator('.react-flow__node')).toContainText('Synthetic test functional region');
    await confirmation.check();await execute.click();
    await expect(panel).toContainText('reuse historical records without another call');
    const cached=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(cached.tasks).toHaveLength(3);expect(requests).toBe(2);
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await expect.poll(async()=>{
      const graph=await page.getByLabel('Model-inferred semantic region graph').boundingBox();
      const node=await page.locator('.react-flow__node').boundingBox();
      return !!graph&&!!node&&node.x>=graph.x&&node.x+node.width<=graph.x+graph.width;
    }).toBe(true);
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath('semantic-analysis-phone.png'),fullPage:true});
    // An externally triggered scan may update the page only through events, not page mutations or resent model requests.
    await mkdir(join(root,'newer'));await writeFile(join(root,'newer','main.py'),'def added():\n    return 2\n');
    const scanned=await page.request.post(`/api/workspaces/${workspace.id}/scan`,{headers});
    expect(scanned.status()).toBe(200);
    await expect(page.getByRole('button',{name:'Semantic regions',exact:true})).toBeDisabled();
    await expect(page.locator('.react-flow__node').filter({hasText:'newer'})).toHaveCount(1);
    await expect(page.locator('.inspector')).not.toContainText('Synthetic test functional region');
    await expect(page.locator('.inspector')).toContainText('Make work visible');
    expect(requests).toBe(2);
  } finally {await rm(root,{recursive:true,force:true});}
});
