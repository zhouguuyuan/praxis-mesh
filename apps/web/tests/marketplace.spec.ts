import { test, expect } from '@playwright/test';

const permissions=['network','process.execute','workspace.read','workspace.write'];
const entry={id:'orchestra',repository:'zhouguuyuan/orchestra',version:'0.1.2',revision:'9b55804e516250d04e5851959c6a42f9bb42f817',description:'Orchestra 旧描述',deployment_permissions:permissions};

async function openMarketplace(page:import('@playwright/test').Page) {
  await page.goto('/?page=settings');
  await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
  await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'模型调度',exact:true}).click();
  await page.getByRole('button',{name:'服务连接',exact:true}).click();
  return page.getByRole('region',{name:'服务连接'});
}

function installedPlugin(version:string,previous?:string) {
  return {id:'orchestra',version,enabled:true,compatible:true,execution_supported:true,
    granted_permissions:permissions,manifest:{name:'Orchestra',description:'Orchestra 旧描述',permissions},extensions:[],
    source:{deployment:{previous_version:previous,service_state:{status:'ready',running:true,url:version==='0.1.2'?'http://127.0.0.1:18081':'http://127.0.0.1:18080'}}}};
}

test('绑定的独立 Orchestra 只允许检查状态并在工作台查看模型池',async({page})=>{
  const plugin=installedPlugin('0.1.1','0.1.0');
  Object.assign(plugin.source.deployment.service_state,{owner:'external'});
  await page.route('**/api/plugins/marketplace',r=>r.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/plugins',r=>r.fulfill({json:{profile:'minimal',plugins:[plugin]}}));
  const market=await openMarketplace(page);
  await expect(market).toContainText('已绑定外部实例');
  await expect(market.getByRole('button',{name:/启用服务|停用服务|升级到|切回/})).toHaveCount(0);
  await expect(market.locator('a[href^="http://127."]')).toHaveCount(0);
  expect(await market.innerText()).not.toMatch(/orchestra|machinepilot/i);
  await page.getByRole('button',{name:'模型池',exact:true}).click();
  await expect(page.locator('.gateway-hero')).toBeVisible();
  await expect(page).toHaveURL(/page=gateway/);
  await page.getByRole('button',{name:'扩展',exact:true}).click();
  await expect(page.getByRole('heading',{name:'平台插件与 Profile'})).toBeVisible();
  await expect(page.locator('main')).not.toContainText(/orchestra|machinepilot|任务执行器/i);
});

test('市场固定来源、明确授权、一键部署和常驻开关的手机布局',async({page},testInfo)=>{
  let deployed=false;
  let running=true;
  let runtimeReads=0;
  await page.route('**/api/runtimes',route=>{runtimeReads++;return route.fulfill({json:{runtimes:deployed?[{id:'orchestra',available:true,capabilities:{}}]:[]}});});
  const calls:string[]=[];
  await page.route('**/api/plugins',async route=>{
    await route.fulfill({json:{profile:'minimal',plugins:deployed?[{
      id:'orchestra',version:'0.1.2',enabled:true,compatible:true,execution_supported:true,
      granted_permissions:permissions,manifest:{name:'Orchestra',description:'Orchestra 旧描述',permissions},extensions:[],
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
  await page.getByRole('button',{name:'模型调度',exact:true}).click();
  await page.getByRole('button',{name:'服务连接',exact:true}).click();
  const market=page.getByRole('region',{name:'服务连接'});
  await expect(market.getByRole('heading',{name:'任务执行器',exact:true})).toBeVisible();
  await expect(market.getByRole('heading',{name:'服务连接',exact:true})).toBeInViewport();
  await expect(market.getByRole('link',{name:'查看源码与许可'})).toHaveAttribute('href','https://github.com/zhouguuyuan/orchestra');
  await market.getByRole('button',{name:'部署并启用',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog.getByRole('button',{name:'部署并启用',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'部署并启用',exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('Provider 与模型任务尚未验收');
  await expect.poll(()=>runtimeReads).toBeGreaterThanOrEqual(2);
  await market.getByRole('button',{name:'停用服务',exact:true}).click();
  await expect(market).toContainText('服务已停止');
  await market.getByRole('button',{name:'启用服务',exact:true}).click();
  await expect(market).toContainText('本机服务已就绪');
  await market.getByRole('button',{name:'刷新状态',exact:true}).click();
  await expect.poll(()=>calls).toEqual(['deploy','off','on','status']);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('model-service-phone.png'),fullPage:true});
});

test('升级与切回均明确授权，等待时禁用开关，切换后不保留旧端点',async({page},testInfo)=>{
  let version='0.1.1';
  let previous:string|undefined;
  const calls:unknown[]=[];
  let release:()=>void=()=>{};
  await page.route('**/api/plugins/marketplace',route=>route.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/plugins',route=>route.fulfill({json:{profile:'minimal',plugins:[installedPlugin(version,previous)]}}));
  await page.route('**/api/plugins/orchestra/service/status',route=>route.fulfill({json:{status:'ready',running:true,url:'http://127.0.0.1:18080'}}));
  await page.route('**/api/plugins/orchestra/upgrade',async route=>{
    calls.push(route.request().postDataJSON());
    await new Promise<void>(resolve=>{release=resolve;});
    version='0.1.2';previous='0.1.1';
    await route.fulfill({json:{changed:true,status:'installed_unconfigured'}});
  });
  await page.route('**/api/plugins/orchestra/activate',async route=>{
    calls.push(route.request().postDataJSON());
    version='0.1.1';previous='0.1.2';
    await route.fulfill({json:{changed:true,status:'installed_unconfigured'}});
  });
  const market=await openMarketplace(page);
  await expect(market).toContainText('已部署版本 0.1.1');
  await market.getByRole('button',{name:'刷新状态',exact:true}).click();
  await expect(market.locator('details code').first()).toHaveText('http://127.0.0.1:18080');
  await expect(market.locator('a[href^="http://127."]')).toHaveCount(0);
  await market.getByRole('button',{name:'升级到 0.1.2',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText('不迁移旧账本');
  await expect(dialog.getByRole('button',{name:'升级到 0.1.2',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'升级到 0.1.2',exact:true}).click();
  await expect.poll(()=>calls.length).toBe(1);
  await expect(page.locator('section[aria-label="服务连接"] button').filter({hasText:'停用服务'})).toBeDisabled();
  await expect(dialog.getByRole('button',{name:'取消',exact:true})).toBeDisabled();
  release();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('已部署版本 0.1.2');
  await expect(market.locator('details code').first()).toHaveText('http://127.0.0.1:18081');
  await expect(market.locator('a[href^="http://127."]')).toHaveCount(0);
  expect(calls[0]).toEqual({granted_permissions:permissions,version:entry.version,revision:entry.revision});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await market.screenshot({path:testInfo.outputPath('orchestra-upgrade-phone.png')});
  await market.getByRole('button',{name:'切回 0.1.1',exact:true}).click();
  await expect(dialog.getByRole('button',{name:'切回 0.1.1',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'切回 0.1.1',exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('已部署版本 0.1.1');
  expect(calls[1]).toEqual({version:'0.1.1',granted_permissions:permissions});
  await expect(market.locator('details code').first()).toHaveText('http://127.0.0.1:18080');
  await expect(market.locator('a[href^="http://127."]')).toHaveCount(0);
});

test('升级失败保留确认框并刷新实际版本，不虚报恢复成功',async({page})=>{
  await page.route('**/api/plugins/marketplace',route=>route.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/plugins',route=>route.fulfill({json:{profile:'minimal',plugins:[installedPlugin('0.1.1')]}}));
  await page.route('**/api/plugins/orchestra/upgrade',route=>route.fulfill({status:409,json:{detail:'候选服务停止未确认，恢复失败'}}));
  const market=await openMarketplace(page);
  await market.getByRole('button',{name:'升级到 0.1.2',exact:true}).click();
  const dialog=page.getByRole('dialog');
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'升级到 0.1.2',exact:true}).click();
  await expect(dialog.getByRole('alert')).toContainText('恢复失败');
  await expect(dialog).toBeVisible();
  await expect(page.locator('section[aria-label="服务连接"]')).toContainText('已部署版本 0.1.1');
  await expect(page.getByText('所选版本操作已完成。',{exact:false})).toHaveCount(0);
});


test('仅安装执行器不启动服务时deploy传start_service:false且如实提示native可用',async({page})=>{
  let deployed=false;
  let runtimeReads=0;
  const bodies:unknown[]=[];
  await page.route('**/api/plugins/marketplace',route=>route.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/runtimes',route=>{runtimeReads++;return route.fulfill({json:{runtimes:deployed?[{id:'orchestra',available:true,capabilities:{native_tasks:true}}]:[]}});});
  await page.route('**/api/plugins',route=>route.fulfill({json:{profile:'minimal',plugins:deployed?[{
    id:'orchestra',version:'0.1.2',enabled:true,compatible:true,execution_supported:true,
    granted_permissions:permissions,manifest:{name:'Orchestra',description:'Orchestra 旧描述',permissions},extensions:[],
    source:{deployment:{service_state:{status:'not_started',running:false},runtime:{native:{channels:['claude-native','claude-official']}}}},
  }]:[]}}));
  await page.route('**/api/plugins/orchestra/deploy',async route=>{
    bodies.push(route.request().postDataJSON());
    deployed=true;
    await route.fulfill({status:201,json:{status:'installed_unconfigured',changed:true,service:{status:'off',running:false}}});
  });
  const market=await openMarketplace(page);
  await market.getByRole('button',{name:'部署并启用',exact:true}).click();
  const dialog=page.getByRole('dialog');
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByLabel('仅安装执行器，不启动服务',{exact:true}).check();
  await expect(dialog).toContainText('不启动或创建常驻服务');
  await expect(dialog).not.toContainText('用户级常驻服务');
  await dialog.getByRole('button',{name:'仅安装执行器',exact:true}).click();
  await expect(dialog).toBeHidden();
  expect(bodies).toEqual([{granted_permissions:permissions,start_service:false}]);
  await expect(market).toContainText('仅安装执行器，服务未启动');
  await expect(market).toContainText('此版本声明免网关原生任务');
  await expect.poll(()=>runtimeReads).toBeGreaterThanOrEqual(2);
});
