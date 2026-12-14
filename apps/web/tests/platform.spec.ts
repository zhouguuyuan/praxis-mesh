// Real browser → Vite proxy → FastAPI → Platform → SQLite / static scan; no model is started.
import { test, expect } from '@playwright/test';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

test('the real platform registers a directory, creates a task with acceptance goals and scans the project',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-project-'));
  try {
    await writeFile(join(root,'main.py'),'def greet():\n    return "hello"\n');
    await page.goto('/');
    await expect(page.getByText('Platform disconnected',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Workspaces',exact:true}).click();
    await page.getByRole('button',{name:'Connect directory',exact:true}).click();
    await page.getByLabel('Absolute local path').fill(root);
    await page.getByRole('button',{name:'Register persistent workspace',exact:true}).click();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('region',{name:'Project overview'})).toContainText(root.split('/').pop()!);
    await page.getByRole('button',{name:'New task',exact:true}).click();
    await page.getByLabel('Task goal').fill('Inspect temporary project structure');
    await page.getByLabel('Acceptance criteria (one per line)').fill('Structure scan includes main.py');
    await page.getByRole('button',{name:'Create task',exact:true}).click();
    await expect(page.locator('.task-list')).toContainText('Inspect temporary project structure');
    await page.keyboard.press('Escape');
    await expect(page.locator('.run-panel')).toContainText('exit code alone does not prove the task succeeded');
    await page.getByRole('button',{name:'Project intelligence',exact:true}).click();
    await page.getByRole('button',{name:'Scan project',exact:true}).click();
    await page.getByRole('button',{name:'Graph',exact:true}).click();
    await expect(page.locator('.react-flow__node')).toHaveCount(1);
    await page.locator('.react-flow__node').click();
    await expect(page.locator('.inspector')).toContainText('main.py');
    await page.locator('.inspector').getByText('Analysis evidence',{exact:true}).click();
    await expect(page.locator('.inspector')).toContainText('Not specifically assessed; low risk cannot be inferred');
    await page.screenshot({path:testInfo.outputPath('real-local-platform.png'),fullPage:true});
    await page.getByRole('button',{name:'Gateway',exact:true}).click();
    await page.getByText('Advanced: task capability suggestions',{exact:true}).click();
    await page.getByRole('button',{name:'Suggest requirements without executing a model',exact:true}).click();
    await expect(page.getByRole('heading',{name:/Suggested tier/})).toBeVisible();
    await expect(page.locator('.memory-record')).toContainText('served model:Unknown; actual cost:Unknown');
    await page.getByRole('button',{name:'Extensions',exact:true}).click();
    await page.getByLabel('Plugin source directory').fill(resolve('../../examples/plugin'));
    await page.getByRole('button',{name:'Install and keep disabled',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('example.context');
    await expect(page.locator('.feature-row')).toContainText('Disabled');
    await page.getByRole('button',{name:'Review permissions and enable',exact:true}).click();
    await expect(page.getByRole('dialog')).toContainText('This plugin declares no additional permissions');
    await page.getByRole('button',{name:'Enable with selected permissions',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('Enabled');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('real-local-plugins-phone.png'),fullPage:true});

    // High-risk plans must be blocked by domain authorization; this step calls no model and creates no new Task.
    const headers={Authorization:'Bearer browser-integration-test-only'};
    const workspaces=await (await page.request.get('/api/workspaces',{headers})).json();
    const workspaceId=workspaces.workspaces.find((row:{root:string})=>row.root===root).id;
    const created=await page.request.post('/api/automation/jobs',{headers,data:{id:'browser-job',risk:'high',
      task:{workspace_id:workspaceId,goal:'Inspect high-risk blocking boundary',acceptance:['Unauthorized tasks must not run']},run:{runtime:'never-started-fixture'}}});
    expect(created.status()).toBe(201);
    await page.getByRole('button',{name:'Automation',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('Disabled');
    await page.getByRole('button',{name:'Enable',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('Enabled');
    await page.getByRole('button',{name:'Queue once',exact:true}).click();
    await expect(page.locator('.memory-record')).toContainText('queued');
    await page.getByRole('button',{name:'Explicitly run one global tick',exact:true}).click();
    await expect(page.locator('.memory-record')).toContainText('blocked');
    await expect(page.locator('.memory-record')).toContainText('This service does not authorize high-risk business execution');
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  } finally {
    await rm(root,{recursive:true,force:true});
  }
});
