import { test, expect } from '@playwright/test';

const permissions=['network','process.execute','workspace.read','workspace.write'];

test('市场固定来源、明确授权、一键部署和常驻开关的手机布局',async({page},testInfo)=>{
  let deployed=false;
  let running=true;
  const calls:string[]=[];
  await page.route('**/api/plugins',async route=>{
    await route.fulfill({json:{profile:'minimal',plugins:deployed?[{
      id:'orchestra',version:'0.1.0',enabled:true,compatible:true,execution_supported:true,
      granted_permissions:permissions,manifest:{name:'Orchestra',description:'可选独立项目',permissions},extensions:[],
      source:{deployment:{service_state:{status:running?'ready':'off',running,url:'http://127.0.0.1:18080'}}},
    }]:[]}});
  });
  await page.route('**/api/plugins/orchestra/deploy',async route=>{
    expect(route.request().postDataJSON()).toEqual({granted_permissions:permissions});
    deployed=true;
    calls.push('deploy');
    await route.fulfill({status:201,json:{status:'installed_unconfigured',changed:true,service:{status:'ready',running:true}}});
  });
  await page.route('**/api/plugins/orchestra/service/*',async route=>{
    const action=route.request().url().split('/').pop()!;
    calls.push(action);
    if(action==='off')running=false;
    if(action==='on')running=true;
    await route.fulfill({json:{status:running?'ready':'off',running,url:'http://127.0.0.1:18080'}});
  });
  await page.goto('/?page=settings');
  await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
  await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'扩展',exact:true}).click();
  const market=page.getByRole('region',{name:'插件市场'});
  await expect(market.getByRole('heading',{name:'Orchestra',exact:true})).toBeVisible();
  await expect(market.getByRole('heading',{name:'插件市场',exact:true})).toBeInViewport();
  await expect(market.getByRole('link',{name:'查看独立源码与许可'})).toHaveAttribute('href','https://github.com/zhouguuyuan/orchestra');
  await market.getByRole('button',{name:'部署并启用',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog.getByRole('button',{name:'部署并启用',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'部署并启用',exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('Provider 与模型任务尚未验收');
  await market.getByRole('button',{name:'停用服务',exact:true}).click();
  await expect(market).toContainText('服务已停止');
  await market.getByRole('button',{name:'启用服务',exact:true}).click();
  await expect(market).toContainText('本机服务已就绪');
  await market.getByRole('button',{name:'刷新状态',exact:true}).click();
  await expect.poll(()=>calls).toEqual(['deploy','off','on','status']);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('orchestra-marketplace-phone.png'),fullPage:true});
});
