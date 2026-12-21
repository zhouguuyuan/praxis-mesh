// 浏览器→HTTP→semantic_service→SDK→真实合成输出子进程；不调用模型或生产数据。
import { test, expect } from '@playwright/test';
import { mkdtemp, mkdir, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('显式 Sub/Super 分析、真实 Task/Run、语义图区划与缓存复用',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-semantic-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let requests=0;
  page.on('request',request=>{if(new URL(request.url()).pathname.endsWith('/map/understand'))requests++;});
  try {
    for(const name of ['alpha','beta']){await mkdir(join(root,name));await writeFile(join(root,name,'main.py'),'def example():\n    return 1\n');}
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    const response=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(response.status()).toBe(201);
    const workspace=await response.json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'项目认知',exact:true}).click();
    const panel=page.getByRole('region',{name:'无头项目语义分析'});
    await panel.getByText('配置本次无头分析',{exact:true}).click();
    await panel.getByLabel('Sub Runtime',{exact:true}).selectOption('browser-analysis-fixture');
    await panel.getByLabel('Super Runtime',{exact:true}).selectOption('browser-analysis-fixture');
    const execute=panel.getByRole('button',{name:'开始 AI 深入理解',exact:true});
    await expect(execute).toBeDisabled();
    expect(requests).toBe(0);
    const confirmation=panel.getByLabel('确认将分析上下文交给所选 Runtime，可能发送到其外部服务并消耗额度');
    await confirmation.check();
    await execute.click();
    await expect(panel).toContainText('本次分析状态：完整');
    await panel.getByText('查看分析来源与执行记录',{exact:true}).click();
    await expect(execute).toBeDisabled();
    await expect(panel).toContainText('实际模型：未报告');
    expect(requests).toBe(1);
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks).toHaveLength(3);
    expect(tasks.tasks.every((task:{status:string})=>task.status==='awaiting_acceptance')).toBe(true);
    for(const task of tasks.tasks){
      const runs=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
      expect(runs.runs).toHaveLength(1);expect(runs.runs[0].runtime).toBe('browser-analysis-fixture');
      expect(runs.runs[0].process_exit_code).toBe(0);
    }
    await page.getByRole('button',{name:'语义区划',exact:true}).click();
    await page.getByRole('button',{name:'关系图',exact:true}).click();
    await expect(page.locator('.react-flow__node')).toHaveCount(1);
    await expect(page.locator('.react-flow__node')).toContainText('合成测试功能区');
    await confirmation.check();await execute.click();
    await expect(panel).toContainText('复用历史记录，不重新调用');
    const cached=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(cached.tasks).toHaveLength(3);expect(requests).toBe(2);
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await expect.poll(async()=>{
      const graph=await page.getByLabel('模型推断语义区划关系图').boundingBox();
      const node=await page.locator('.react-flow__node').boundingBox();
      return !!graph&&!!node&&node.x>=graph.x&&node.x+node.width<=graph.x+graph.width;
    }).toBe(true);
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath('semantic-analysis-phone.png'),fullPage:true});
    await panel.getByRole('button',{name:'打开运行日志'}).first().click();
    await expect(page.getByRole('region',{name:'Run 原始日志'})).toContainText('browser-semantic-fixture-');
    await page.goBack();
    await expect(page.getByLabel('模型推断语义区划关系图')).toBeVisible();
    await expect(panel).toContainText('复用历史记录，不重新调用');
    expect(requests).toBe(2);
    // 外部调用扫描只能经事件更新网页，不能依赖页面 mutation 或重发模型请求。
    await mkdir(join(root,'newer'));await writeFile(join(root,'newer','main.py'),'def added():\n    return 2\n');
    const scanned=await page.request.post(`/api/workspaces/${workspace.id}/scan`,{headers});
    expect(scanned.status()).toBe(200);
    await expect(page.getByRole('button',{name:'语义区划',exact:true})).toBeDisabled();
    await expect(page.locator('.react-flow__node').filter({hasText:'newer'})).toHaveCount(1);
    await expect(page.locator('.inspector')).not.toContainText('合成测试功能区');
    await expect(page.locator('.inspector')).toContainText('让工作可见');
    expect(requests).toBe(2);
  } finally {await rm(root,{recursive:true,force:true});}
});
