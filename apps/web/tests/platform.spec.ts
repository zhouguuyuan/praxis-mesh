// 真实浏览器 → Vite 代理 → FastAPI → Platform → SQLite／静态扫描；不启动模型。
import { test, expect } from '@playwright/test';
import { mkdtemp, writeFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join, resolve } from 'node:path';

test('真实平台登记目录、创建含验收目标的任务并扫描项目',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-project-'));
  try {
    await writeFile(join(root,'main.py'),'def greet():\n    return "hello"\n');
    await page.goto('/');
    await expect(page.getByText('平台未连接',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'工作空间',exact:true}).click();
    await page.getByRole('button',{name:'接入目录',exact:true}).click();
    await page.getByLabel('本机绝对路径').fill(root);
    await page.getByRole('button',{name:'登记持久工作空间',exact:true}).click();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('region',{name:'项目概况'})).toContainText(root.split('/').pop()!);
    await page.getByRole('button',{name:'新任务',exact:true}).click();
    await page.getByLabel('任务目标').fill('检查临时项目的结构');
    await page.getByLabel('验收条件（每行一项）').fill('结构扫描中包含 main.py');
    await page.getByRole('button',{name:'创建任务',exact:true}).click();
    await expect(page.locator('.task-list')).toContainText('检查临时项目的结构');
    await page.keyboard.press('Escape');
    await expect(page.locator('.run-panel')).toContainText('退出码不单独证明任务成功');
    await page.getByRole('button',{name:'项目认知',exact:true}).click();
    await page.getByRole('button',{name:'一键识别项目',exact:true}).click();
    await page.getByRole('button',{name:'关系图',exact:true}).click();
    await expect(page.locator('.react-flow__node')).toHaveCount(1);
    await page.locator('.react-flow__node').click();
    await expect(page.locator('.inspector')).toContainText('main.py');
    await page.locator('.inspector').getByText('分析依据',{exact:true}).click();
    await expect(page.locator('.inspector')).toContainText('尚未专项评估，不能据此判断低风险');
    await page.screenshot({path:testInfo.outputPath('real-local-platform.png'),fullPage:true});
    await page.getByRole('button',{name:'模型调度',exact:true}).click();
    await page.getByText('高级：任务能力建议',{exact:true}).click();
    await page.getByRole('button',{name:'计算需求建议，不执行模型',exact:true}).click();
    await expect(page.getByRole('heading',{name:/建议等级/})).toBeVisible();
    await expect(page.locator('.memory-record')).toContainText('实际服务模型：未知；实际成本：未知');
    await page.getByRole('button',{name:'扩展',exact:true}).click();
    await page.getByLabel('插件源目录').fill(resolve('../../examples/plugin'));
    await page.getByRole('button',{name:'安装并保持禁用',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('example.context');
    await expect(page.locator('.feature-row')).toContainText('已禁用');
    await page.getByRole('button',{name:'检查权限并启用',exact:true}).click();
    await expect(page.getByRole('dialog')).toContainText('此插件未声明额外权限');
    await page.getByRole('button',{name:'按所选权限启用',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('已启用');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('real-local-plugins-phone.png'),fullPage:true});

    // 高风险计划必须被领域授权阻止；此步骤不调用模型，也不产生新 Task。
    const headers={Authorization:'Bearer browser-integration-test-only'};
    const workspaces=await (await page.request.get('/api/workspaces',{headers})).json();
    const workspaceId=workspaces.workspaces.find((row:{root:string})=>row.root===root).id;
    const created=await page.request.post('/api/automation/jobs',{headers,data:{id:'browser-job',risk:'high',
      task:{workspace_id:workspaceId,goal:'检查高风险阻止边界',acceptance:['未授权任务不得运行']},run:{runtime:'never-started-fixture'}}});
    expect(created.status()).toBe(201);
    await page.getByRole('button',{name:'自动化',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('已禁用');
    await page.getByRole('button',{name:'启用',exact:true}).click();
    await expect(page.locator('.feature-row')).toContainText('已启用');
    await page.getByRole('button',{name:'排队一次',exact:true}).click();
    await expect(page.locator('.memory-record')).toContainText('queued');
    await page.getByRole('button',{name:'显式执行一次全局 tick',exact:true}).click();
    await expect(page.locator('.memory-record')).toContainText('blocked');
    await expect(page.locator('.memory-record')).toContainText('不授予高风险业务执行权');
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  } finally {
    await rm(root,{recursive:true,force:true});
  }
});
