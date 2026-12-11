// 临时 API/SQLite 的真实快照消费，不拦截网络、不调用模型。
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('组织交互图显示真实任职、空缺与持久消息且手机不横溢',async({page},testInfo)=>{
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
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const workspace=await post('/workspaces',{path:root,kind:'persistent'});
    const org=await post('/organizations',{name:'关系图验收组织',workspace_id:workspace.id});
    const active=await post(`/organizations/${org.id}/roles`,{name:'交付职责',purpose:'图的当前任职验收'});
    const vacant=await post(`/organizations/${org.id}/roles`,{name:'空缺协作职责',purpose:'空缺仍保留消息'});
    const old=await post(`/organizations/${org.id}/roles`,{name:'到期职责',purpose:'不能把到期任职画成有效'});
    const agent=await post(`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'graph-fixture-runtime'});
    const expired=await post(`/agents/${agent.id}/appointments`,{role_id:old.id,ttl:0.001});
    await expect.poll(()=>Date.now()/1000).toBeGreaterThan(expired.expires_at);
    // 租约失效同时标记失联；通过公开恢复入口再申请新任职，不绕生命周期约束。
    const recovered=await page.request.post(`/api/agents/${agent.id}/recover`,{headers});
    expect(recovered.status(),await recovered.text()).toBe(200);
    await post(`/agents/${agent.id}/appointments`,{role_id:active.id,ttl:300});
    const message=await post(`/organizations/${org.id}/messages`,{role_id:vacant.id,sender:'human',kind:'request',content:'空缺职责保留的图验收消息'});
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await page.getByRole('button',{name:'切换浅色主题',exact:true}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme','light');
    const graph=page.getByRole('region',{name:'组织交互图',exact:true});
    await expect(graph.locator('[data-node-kind="agent"]')).toHaveCount(1);
    await expect(graph.locator('[data-node-kind="role"]')).toHaveCount(3);
    await expect(graph.locator('[data-node-kind="sender"]')).toHaveCount(1);
    await expect(graph.locator(`[data-record-id="${vacant.id}"]`)).toContainText('空缺 1');
    await expect(graph.locator(`[data-record-id="${old.id}"]`)).toContainText('有效任职 0/1');
    await expect(graph.locator('.org-graph-edge-appointment')).toHaveCount(1);
    await expect(graph.locator('.org-graph-edge-reserved')).toHaveCount(0);
    await expect(graph.locator('.org-graph-edge-message')).toHaveCount(1);
    const messageEdge=graph.locator('.org-graph-edge-message');
    await messageEdge.focus();
    await messageEdge.press('Enter');
    await expect(graph.locator('.org-graph-detail')).toContainText(message.id);
    await expect(graph.locator('.org-graph-detail')).toContainText('空缺职责保留的图验收消息');
    await expect(page.getByRole('table').filter({hasText:'空缺职责保留的图验收消息'})).toBeVisible();
    await graph.locator('.react-flow__controls-fitview').click();
    await graph.screenshot({path:testInfo.outputPath('organization-graph-desktop.png')});
    await page.setViewportSize({width:390,height:844});
    await expect.poll(()=>graph.locator('.org-graph-canvas').evaluate(element=>element.clientWidth)).toBeLessThan(390);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await graph.screenshot({path:testInfo.outputPath('organization-graph-phone.png')});
    // 手机导航不呈现桌面主题按钮，返回桌面使用正常入口，不强点隐藏控件。
    await page.setViewportSize({width:1280,height:900});
    await page.getByRole('button',{name:'切换深色主题',exact:true}).click();
    await expect(page.locator('html')).toHaveAttribute('data-theme','dark');
    await graph.screenshot({path:testInfo.outputPath('organization-graph-dark.png')});
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
