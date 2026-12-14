import { test, expect } from '@playwright/test';

const permissions=['network','process.execute','workspace.read','workspace.write'];
const entry={id:'orchestra',repository:'zhouguuyuan/orchestra',version:'0.1.2',revision:'9b55804e516250d04e5851959c6a42f9bb42f817',description:'Optional independent project',deployment_permissions:permissions};

async function openMarketplace(page:import('@playwright/test').Page) {
  await page.goto('/?page=settings');
  await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
  await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Extensions',exact:true}).click();
  return page.getByRole('region',{name:'Plugin marketplace'});
}

function installedPlugin(version:string,previous?:string) {
  return {id:'orchestra',version,enabled:true,compatible:true,execution_supported:true,
    granted_permissions:permissions,manifest:{name:'Orchestra',description:'Optional independent project',permissions},extensions:[],
    source:{deployment:{previous_version:previous,service_state:{status:'ready',running:true,url:version==='0.1.2'?'http://127.0.0.1:18081':'http://127.0.0.1:18080'}}}};
}

test('mobile layout for pinned marketplace sources, explicit authorization, one-click deployment and the resident toggle',async({page},testInfo)=>{
  let deployed=false;
  let running=true;
  let runtimeReads=0;
  await page.route('**/api/runtimes',route=>{runtimeReads++;return route.fulfill({json:{runtimes:deployed?[{id:'orchestra',available:true,capabilities:{}}]:[]}});});
  const calls:string[]=[];
  await page.route('**/api/plugins',async route=>{
    await route.fulfill({json:{profile:'minimal',plugins:deployed?[{
      id:'orchestra',version:'0.1.2',enabled:true,compatible:true,execution_supported:true,
      granted_permissions:permissions,manifest:{name:'Orchestra',description:'Optional independent project',permissions},extensions:[],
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
  await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
  await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
  await page.getByRole('button',{name:'Extensions',exact:true}).click();
  const market=page.getByRole('region',{name:'Plugin marketplace'});
  await expect(market.getByRole('heading',{name:'Orchestra',exact:true})).toBeVisible();
  await expect(market.getByRole('heading',{name:'Plugin marketplace',exact:true})).toBeInViewport();
  await expect(market.getByRole('link',{name:'View independent source and license'})).toHaveAttribute('href','https://github.com/zhouguuyuan/orchestra');
  await market.getByRole('button',{name:'Deploy and enable',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog.getByRole('button',{name:'Deploy and enable',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'Deploy and enable',exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('Provider and model tasks have not been accepted');
  await expect.poll(()=>runtimeReads).toBeGreaterThanOrEqual(2);
  await market.getByRole('button',{name:'Disable service',exact:true}).click();
  await expect(market).toContainText('Service stopped');
  await market.getByRole('button',{name:'Enable service',exact:true}).click();
  await expect(market).toContainText('Local service ready');
  await market.getByRole('button',{name:'Refresh status',exact:true}).click();
  await expect.poll(()=>calls).toEqual(['deploy','off','on','status']);
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('orchestra-marketplace-phone.png'),fullPage:true});
});

test('upgrade and switch-back each require explicit authorization; toggles are disabled while waiting and old endpoints are not kept after switching',async({page},testInfo)=>{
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
  await expect(market).toContainText('Deployed version 0.1.1');
  await market.getByRole('button',{name:'Refresh status',exact:true}).click();
  await expect(market.getByRole('link',{name:'Open Orchestra console'})).toHaveAttribute('href','http://127.0.0.1:18080');
  await market.getByRole('button',{name:'Upgrade to 0.1.2',exact:true}).click();
  const dialog=page.getByRole('dialog');
  await expect(dialog).toContainText('the old ledger is not migrated');
  await expect(dialog.getByRole('button',{name:'Upgrade to 0.1.2',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'Upgrade to 0.1.2',exact:true}).click();
  await expect.poll(()=>calls.length).toBe(1);
  await expect(page.locator('section[aria-label="Plugin marketplace"] button').filter({hasText:'Disable service'})).toBeDisabled();
  await expect(dialog.getByRole('button',{name:'Cancel',exact:true})).toBeDisabled();
  release();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('Deployed version 0.1.2');
  await expect(market.getByRole('link',{name:'Open Orchestra console'})).toHaveAttribute('href','http://127.0.0.1:18081');
  expect(calls[0]).toEqual({granted_permissions:permissions,version:entry.version,revision:entry.revision});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await market.screenshot({path:testInfo.outputPath('orchestra-upgrade-phone.png')});
  await market.getByRole('button',{name:'Switch back to 0.1.1',exact:true}).click();
  await expect(dialog.getByRole('button',{name:'Switch back to 0.1.1',exact:true})).toBeDisabled();
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'Switch back to 0.1.1',exact:true}).click();
  await expect(dialog).toBeHidden();
  await expect(market).toContainText('Deployed version 0.1.1');
  expect(calls[1]).toEqual({version:'0.1.1',granted_permissions:permissions});
  await expect(market.getByRole('link',{name:'Open Orchestra console'})).toHaveAttribute('href','http://127.0.0.1:18080');
});

test('a failed upgrade keeps the confirmation dialog and refreshes the actual version without falsely reporting recovery',async({page})=>{
  await page.route('**/api/plugins/marketplace',route=>route.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/plugins',route=>route.fulfill({json:{profile:'minimal',plugins:[installedPlugin('0.1.1')]}}));
  await page.route('**/api/plugins/orchestra/upgrade',route=>route.fulfill({status:409,json:{detail:'Candidate service stop unconfirmed; restore failed'}}));
  const market=await openMarketplace(page);
  await market.getByRole('button',{name:'Upgrade to 0.1.2',exact:true}).click();
  const dialog=page.getByRole('dialog');
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByRole('button',{name:'Upgrade to 0.1.2',exact:true}).click();
  await expect(dialog.getByRole('alert')).toContainText('restore failed');
  await expect(dialog).toBeVisible();
  await expect(page.locator('section[aria-label="Plugin marketplace"]')).toContainText('Deployed version 0.1.1');
  await expect(page.getByText('Selected version operation completed.',{exact:false})).toHaveCount(0);
});


test('install-only executor deploy sends start_service:false and truthfully reports native availability',async({page})=>{
  let deployed=false;
  let runtimeReads=0;
  const bodies:unknown[]=[];
  await page.route('**/api/plugins/marketplace',route=>route.fulfill({json:{plugins:[entry]}}));
  await page.route('**/api/runtimes',route=>{runtimeReads++;return route.fulfill({json:{runtimes:deployed?[{id:'orchestra',available:true,capabilities:{native_tasks:true}}]:[]}});});
  await page.route('**/api/plugins',route=>route.fulfill({json:{profile:'minimal',plugins:deployed?[{
    id:'orchestra',version:'0.1.2',enabled:true,compatible:true,execution_supported:true,
    granted_permissions:permissions,manifest:{name:'Orchestra',description:'Optional independent project',permissions},extensions:[],
    source:{deployment:{service_state:{status:'not_started',running:false},runtime:{native:{channels:['claude-native','claude-official']}}}},
  }]:[]}}));
  await page.route('**/api/plugins/orchestra/deploy',async route=>{
    bodies.push(route.request().postDataJSON());
    deployed=true;
    await route.fulfill({status:201,json:{status:'installed_unconfigured',changed:true,service:{status:'off',running:false}}});
  });
  const market=await openMarketplace(page);
  await market.getByRole('button',{name:'Deploy and enable',exact:true}).click();
  const dialog=page.getByRole('dialog');
  for(const permission of permissions)await dialog.getByLabel(permission,{exact:true}).check();
  await dialog.getByLabel('Install executor only, without starting a service',{exact:true}).check();
  await expect(dialog).toContainText('without creating or starting a resident service');
  await expect(dialog).not.toContainText('user-level resident service');
  await dialog.getByRole('button',{name:'Install executor only',exact:true}).click();
  await expect(dialog).toBeHidden();
  expect(bodies).toEqual([{granted_permissions:permissions,start_service:false}]);
  await expect(market).toContainText('Executor installed only; service not started');
  await expect(market).toContainText('this version declares gateway-free native tasks');
  await expect.poll(()=>runtimeReads).toBeGreaterThanOrEqual(2);
});
