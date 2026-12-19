import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, readFile, rm, access } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers={Authorization:'Bearer client-browser-test-only'};
async function connect(page:Page, workspace='') {
  await page.goto(`/?page=settings${workspace?`&workspace=${workspace}`:''}`);
  await page.getByLabel(/本机平台访问令牌/).fill('client-browser-test-only');
  await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
  await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'扩展',exact:true}).click();
}

test('真实临时 HOME 的 Skills、Hook metadata、上游入口和手机布局',async({page},testInfo)=>{
  await connect(page);
  const region=page.getByRole('region',{name:'Skills 与 Hooks'});
  await expect(region.getByRole('heading',{name:'find-skills',exact:true})).toBeVisible();
  await region.getByLabel('筛选能力').fill('not-installed');
  await expect(region.getByText('没有匹配的技能，调整筛选条件试试。')).toBeVisible();
  await region.getByLabel('筛选能力').fill('');
  await region.getByRole('button',{name:'Hooks',exact:true}).click();
  await expect(region.getByRole('heading',{name:'SessionStart',exact:true})).toBeVisible();
  expect(await region.textContent()).not.toContain('SYNTHETIC_SECRET_COMMAND');
  await region.getByRole('button',{name:'发现更多',exact:true}).click();
  await expect(region.getByRole('heading',{name:'frontend-design',exact:true})).toBeVisible();
  await expect(region.getByText('优先复用已有安装；这里只发现配置，尚未验证当前会话。')).toBeVisible();
  await expect(region.getByRole('link',{name:'查看上游源码'})).toHaveCount(3);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('skills-hooks-phone.png'),fullPage:true});
});

test('项目级技能指南预览、确认安装、发现与卸载，不写 settings',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-client-project-'));
  try {
    const response=await page.request.post('http://127.0.0.1:4188/api/workspaces',{headers,data:{path:root}});
    expect(response.status()).toBe(201);
    const workspace=(await response.json()).id;
    await connect(page,workspace);
    const region=page.getByRole('region',{name:'Skills 与 Hooks'});
    await region.getByText('接入此客户端：技能发现或平台 Hook',{exact:true}).click();
    await expect(region.getByRole('combobox',{name:'接入作用域',exact:true})).toHaveValue('project');
    await region.getByRole('button',{name:'预览安装',exact:true}).click();
    const dialog=page.getByRole('dialog');
    await expect(dialog).toContainText('praxismesh-skills/SKILL.md');
    const guide=join(root,'.claude/skills/praxismesh-skills/SKILL.md');
    await expect(access(guide)).rejects.toThrow();
    await dialog.getByRole('button',{name:'确认安装',exact:true}).click();
    await expect(dialog).toBeHidden();
    expect(await readFile(guide,'utf-8')).toContain('skills --project .');
    await expect(access(join(root,'.claude/settings.local.json'))).rejects.toThrow();
    await expect(region.getByRole('heading',{name:'praxismesh-skills',exact:true})).toBeVisible();
    await page.screenshot({path:testInfo.outputPath('skills-installed.png'),fullPage:true});
    await region.getByRole('button',{name:'预览卸载此接入',exact:true}).click();
    await dialog.getByRole('button',{name:'确认卸载',exact:true}).click();
    await expect(dialog).toBeHidden();
    await expect(access(guide)).rejects.toThrow();
    await expect(region.getByRole('heading',{name:'praxismesh-skills',exact:true})).toHaveCount(0);
  } finally {
    await rm(root,{recursive:true,force:true});
  }
});


test('选择本机 Agent，预览工作空间、安装两份技能和 MCP，再撤销', async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-agent-'));
  try {
    const response=await page.request.post('/api/workspaces',{headers,data:{path:root}});
    const workspace=(await response.json()).id;
    await connect(page,workspace);
    const setup=page.getByRole('region',{name:'本机 Agent 部署'});
    const row=setup.getByRole('article').filter({hasText:'Claude Code'});
    await row.getByRole('button',{name:'选择部署'}).click();
    const preview=page.getByRole('dialog');
    await expect(preview).toContainText(workspace);
    await expect(preview).toContainText('.claude.json');
    await expect(preview).toContainText('settings.json');
    await expect(preview).toContainText('praxismesh-skills/SKILL.md');
    await preview.getByRole('button',{name:'确认部署'}).click();
    await expect(setup).toContainText('已写入配置');
    await row.getByRole('button',{name:'撤销部署'}).click();
    await preview.getByRole('button',{name:'确认撤销'}).click();
    await expect(setup).toContainText('已撤销本次部署');
  } finally {await rm(root,{recursive:true,force:true});}
});
