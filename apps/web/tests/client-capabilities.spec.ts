import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, readFile, rm, access } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers={Authorization:'Bearer client-browser-test-only'};
async function connect(page:Page, workspace='') {
  await page.goto(`/?page=settings${workspace?`&workspace=${workspace}`:''}`);
  await page.getByLabel(/local platform access token/).fill('client-browser-test-only');
  await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
  await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Extensions',exact:true}).click();
}

test('Skills, Hook metadata, upstream entries and mobile layout in a real temporary HOME',async({page},testInfo)=>{
  await connect(page);
  const region=page.getByRole('region',{name:'Skills and Hooks'});
  await expect(region.getByRole('heading',{name:'find-skills',exact:true})).toBeVisible();
  await region.getByLabel('Filter capabilities').fill('not-installed');
  await expect(region.getByText('No matching skills; try adjusting the filters.')).toBeVisible();
  await region.getByLabel('Filter capabilities').fill('');
  await region.getByRole('button',{name:'Hooks',exact:true}).click();
  await expect(region.getByRole('heading',{name:'SessionStart',exact:true})).toBeVisible();
  expect(await region.textContent()).not.toContain('SYNTHETIC_SECRET_COMMAND');
  await region.getByRole('button',{name:'Discover more',exact:true}).click();
  await expect(region.getByRole('heading',{name:'frontend-design',exact:true})).toBeVisible();
  await expect(region.getByText('Reuse existing installs first; this only discovers configuration and has not verified the current session.')).toBeVisible();
  await expect(region.getByRole('link',{name:'View upstream source'})).toHaveCount(3);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('skills-hooks-phone.png'),fullPage:true});
});

test('project skill guide preview, installation, discovery and removal leave settings unchanged',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-client-project-'));
  try {
    const response=await page.request.post('http://127.0.0.1:4188/api/workspaces',{headers,data:{path:root}});
    expect(response.status()).toBe(201);
    const workspace=(await response.json()).id;
    await connect(page,workspace);
    const region=page.getByRole('region',{name:'Skills and Hooks'});
    await region.getByText('Connect this client: skill discovery or platform Hook',{exact:true}).click();
    await expect(region.getByRole('combobox',{name:'Integration scope',exact:true})).toHaveValue('project');
    await region.getByRole('button',{name:'Preview installation',exact:true}).click();
    const dialog=page.getByRole('dialog');
    await expect(dialog).toContainText('praxismesh-skills/SKILL.md');
    const guide=join(root,'.claude/skills/praxismesh-skills/SKILL.md');
    await expect(access(guide)).rejects.toThrow();
    await dialog.getByRole('button',{name:'Confirm installation',exact:true}).click();
    await expect(dialog).toBeHidden();
    expect(await readFile(guide,'utf-8')).toContain('skills --project .');
    await expect(access(join(root,'.claude/settings.local.json'))).rejects.toThrow();
    await expect(region.getByRole('heading',{name:'praxismesh-skills',exact:true})).toBeVisible();
    await page.screenshot({path:testInfo.outputPath('skills-installed.png'),fullPage:true});
    await region.getByRole('button',{name:'Preview removal of this integration',exact:true}).click();
    await dialog.getByRole('button',{name:'Confirm removal',exact:true}).click();
    await expect(dialog).toBeHidden();
    await expect(access(guide)).rejects.toThrow();
    await expect(region.getByRole('heading',{name:'praxismesh-skills',exact:true})).toHaveCount(0);
  } finally {
    await rm(root,{recursive:true,force:true});
  }
});
