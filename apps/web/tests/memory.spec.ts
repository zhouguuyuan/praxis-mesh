// 真实浏览器→认证 HTTP→ContextEngine／SQLite；不调用模型或生产数据。
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('工作空间记忆写入、更新、外部事件刷新与确认失效',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-memory-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let invalidations=0;
  page.on('request',request=>{if(new URL(request.url()).pathname.endsWith('/invalidate'))invalidations++;});
  try{
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'记忆',exact:true}).click();
    const panel=page.getByRole('region',{name:'工作空间记忆管理'});
    await panel.getByText('写入工作空间记忆',{exact:true}).click();
    await panel.getByLabel('记忆类型',{exact:true}).selectOption('decision');
    await panel.getByLabel('记忆正文',{exact:true}).fill('browser memory original sentinel');
    await panel.getByLabel('记忆来源',{exact:true}).fill('fixture:browser-memory');
    const written=page.waitForResponse(response=>new URL(response.url()).pathname.endsWith('/memory')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'写入记忆',exact:true}).click();
    const record=await (await written).json();
    expect(record.instruction_priority).toBe('data_only');
    await expect(panel.getByRole('status')).toContainText('已写入工作空间记忆');
    await panel.getByLabel('记忆检索词').fill('sentinel');
    await panel.getByRole('button',{name:'检索',exact:true}).click();
    const item=panel.getByRole('article',{name:`记忆记录 ${record.id}`});
    await expect(item).toContainText('browser memory original sentinel');
    await expect(item).toContainText('决策');
    await expect(panel.getByText('使用 SQLite FTS5；宿主未启用本地语义检索。',{exact:true})).toBeVisible();
    await expect(item.getByRole('button',{name:'建立语义索引',exact:true})).toHaveCount(0);
    await item.getByRole('button',{name:'编辑记忆',exact:true}).click();
    await item.getByLabel('更新正文').fill('browser memory revised sentinel');
    await item.getByLabel('更新来源').fill('fixture:browser-'+ 'x'.repeat(200));
    await item.getByRole('button',{name:'保存记忆更新',exact:true}).click();
    await expect(item).toContainText('browser memory revised sentinel');
    await expect(item.getByRole('button',{name:'编辑记忆',exact:true})).toBeVisible();
    const changed=await page.request.patch(`/api/workspaces/${workspace.id}/memory/${record.id}`,{headers,data:{content:'browser memory external sentinel'}});
    expect(changed.status()).toBe(200);
    // 外部更新没有触发组件 mutation，必须由真实 SSE 使检索缓存失效。
    await expect(item).toContainText('browser memory external sentinel');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('workspace-memory-phone.png'),fullPage:true});
    await item.getByRole('button',{name:'使记录失效',exact:true}).click();
    await item.getByRole('button',{name:'保留记录',exact:true}).click();
    expect(invalidations).toBe(0);
    await item.getByRole('button',{name:'使记录失效',exact:true}).click();
    await item.getByRole('button',{name:'确认失效',exact:true}).click();
    await expect(item).toHaveCount(0);
    await expect(panel.getByRole('status')).toContainText('原记录仍保留');
    expect(invalidations).toBe(1);
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks).toHaveLength(0);
  }finally{await rm(root,{recursive:true,force:true});}
});
