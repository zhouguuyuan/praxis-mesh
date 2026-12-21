import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers={Authorization:'Bearer browser-integration-test-only'};
async function login(page:Page) {
  const launch=await page.request.post('/api/auth/launch',{headers});
  expect(launch.status()).toBe(200);
  const {path}=await launch.json();
  await page.goto(path);
  await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
  expect(new URL(page.url()).hash).toBe('');
}

test('真实票据登录后一次接入即识别模块，旧部署和安装环境不占扫描预算',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-one-click-'));
  try {
    for(const dir of ['apps/ui','packages/api','AgentOS/.agentos','AgentOS/core','AgentOS/governance','AgentOS/interfaces','infra/python/lib','standalone/.git'])await mkdir(join(root,dir),{recursive:true});
    await writeFile(join(root,'apps/ui/package.json'),JSON.stringify({scripts:{start:'vite'}}));
    await writeFile(join(root,'apps/ui/main.ts'),'export const example=1;');
    await writeFile(join(root,'packages/api/main.py'),'def main():\n    return 1\n');
    await writeFile(join(root,'AgentOS/core/retired.py'),'raise RuntimeError("not source")');
    await writeFile(join(root,'standalone/main.py'),'def standalone():\n    return 1\n');
    await writeFile(join(root,'infra/python/pyvenv.cfg'),'home=/usr/bin');
    await writeFile(join(root,'infra/python/lib/installed.py'),'raise RuntimeError("not source")');
    await login(page);
    await page.getByRole('button',{name:'工作空间',exact:true}).click();
    await page.getByRole('button',{name:'接入目录',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'接入工作空间'});
    await dialog.getByLabel('本机绝对路径').fill(root);
    await dialog.getByRole('button',{name:'登记持久工作空间',exact:true}).click();
    await expect(dialog).toBeHidden();
    await expect(page.getByRole('region',{name:'项目概况'})).toContainText('3 个文件');
    await expect(page.locator('.project-module')).toHaveCount(2);
    await expect(page.locator('.project-modules')).toContainText('apps/ui');
    await expect(page.locator('.project-modules')).toContainText('packages/api');
    await expect(page.locator('.project-modules')).not.toContainText('AgentOS');
    await page.locator('.project-module').filter({hasText:'packages/api'}).click();
    await expect(page.locator('.inspector')).toContainText('packages/api/main.py');
    expect(await page.locator('main').innerText()).not.toContain('unknown');
    expect(await page.locator('main').innerText()).not.toContain('当前新鲜度未知');
    const workspaces=await (await page.request.get('/api/workspaces',{headers})).json();
    const workspace=workspaces.workspaces.find((row:{root:string})=>row.root===root);
    const map=await (await page.request.get(`/api/workspaces/${workspace.id}/map`,{headers})).json();
    expect(map.discovery.excluded.map((item:{reason:string})=>item.reason)).toEqual(expect.arrayContaining(['legacy_installation','python_environment']));
    expect((await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json()).tasks).toEqual([]);
    await page.setViewportSize({width:1440,height:1000});
    await page.screenshot({path:testInfo.outputPath('one-click-desktop.png')});
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('one-click-phone.png')});
    await page.locator('.linked-projects summary').click();
    await page.getByRole('button',{name:'接入 standalone',exact:true}).click();
    await expect(page.getByRole('region',{name:'项目概况'})).toContainText('standalone 的项目结构');
    await expect(page.getByRole('region',{name:'项目概况'})).toContainText('1 个文件');
  } finally {await rm(root,{recursive:true,force:true});}
});

for(const legacySuper of [false,true]) {
test(`Super/Sub 图形增删排序保存候选，不伪称发布，冲突可刷新恢复（${legacySuper?'兼容 HTTP 池':'统一执行池'}）`,async({page},testInfo)=>{
  let revision='a'.repeat(64);
  let conflict=true;
  const writes:Array<{pool:string;targets:string[];revision:string}>=[];
  const config={schema:'praxismesh.gateway-pools/1',configured:true,available:true,revision,catalog:[
    {id:'first',model:'First model',provider:'channel',agent:'claude_code'},
    {id:'second',model:'Second model',provider:null,agent:'agy'},
    {id:'third',model:'Third model',provider:'other-channel',agent:'claude_code'},
    {id:'official',model:'Official session',provider:null,agent:'claude_code',channel:'claude-official',capabilities:['native_session']},
    {id:'official-task',model:'Official task',provider:null,agent:'claude_code',channel:'claude-official',capabilities:['native_session','native_task']},
    {id:'legacy:channel/historical',model:'Historical HTTP',provider:'channel',agent:null,legacy:true},
  ],pools:[{id:'super',label:'Super',running:['first'],candidate:['first'],target_format:legacySuper?'provider_models':'target_ids'},{id:'sub',label:'Sub',running:['first','second'],candidate:['first','second']}],pending_changes:false,published:false};
  await page.route('**/api/gateway',route=>route.fulfill({json:{schema:'praxismesh.gateway-view/1',configured:true,url:'http://127.0.0.1:8000',sampled_at:1,status:'online',health:{status:'ok',error:null,active:[],recent:[],usage:[]},models:{status:'ok',error:null,providers:[],pools:[]},quota:{status:'ok',error:null,providers:[]}}}));
  await page.route('**/api/gateway/pools',async route=>{
    if(route.request().method()==='PUT') {
      const body=route.request().postDataJSON();writes.push(body);
      if(conflict){conflict=false;revision='b'.repeat(64);await route.fulfill({status:409,json:{detail:'配置已被其他页面修改；请刷新模型池，再重新保存。'}});return;}
      expect(body.revision).toBe(revision);
      config.pools.find(pool=>pool.id===body.pool)!.candidate=body.targets;
      config.pending_changes=true;
      revision='c'.repeat(64);
      await route.fulfill({json:{...config,revision,saved:true,published:false}});return;
    }
    await route.fulfill({json:{...config,revision}});
  });
  await login(page);
  await page.getByRole('button',{name:'模型调度',exact:true}).click();
  await page.getByRole('button',{name:'管理 Super / Sub',exact:true}).click();
  const sub=page.getByRole('region',{name:'Sub 模型池',exact:true});
  await expect(sub.getByLabel('添加到 Sub',{exact:true}).locator('option[value="official"]')).toHaveCount(0);
  await expect(sub.getByLabel('添加到 Sub',{exact:true}).locator('option[value="official-task"]')).toHaveCount(1);
  await expect(page.getByRole('region',{name:'Super 模型池'}).getByLabel('添加到 Super',{exact:true}).locator('option[value="official"]')).toHaveCount(legacySuper?0:1);
  await expect(sub.getByLabel('添加到 Sub',{exact:true}).locator('option[value="legacy:channel/historical"]')).toHaveCount(0);
  await sub.getByLabel('添加到 Sub',{exact:true}).selectOption('third');
  await sub.getByRole('button',{name:'添加成员',exact:true}).click();
  await sub.getByRole('button',{name:'上移 third',exact:true}).click();
  await sub.getByRole('button',{name:'移除 first',exact:true}).click();
  await sub.getByRole('button',{name:'保存 Sub 候选',exact:true}).click();
  await expect(sub.getByRole('alert')).toContainText('配置已被其他页面修改');
  expect(writes).toHaveLength(1);
  await page.getByRole('button',{name:'刷新配置',exact:true}).click();
  await expect.poll(()=>revision).toBe('b'.repeat(64));
  await sub.getByRole('button',{name:'保存 Sub 候选',exact:true}).click();
  await expect(sub.getByRole('status')).toHaveText('候选已保存，运行配置尚未改变。');
  expect(writes.at(-1)?.targets).toEqual(['third','second']);
  await expect(sub).toContainText('运行中：First model → Second model');
  await expect(page.getByRole('region',{name:'Super 模型池'}).getByRole('button',{name:'移除 first',exact:true})).toBeDisabled();
  await page.setViewportSize({width:1440,height:1000});
  await page.screenshot({path:testInfo.outputPath('gateway-pools-desktop.png')});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await sub.scrollIntoViewIfNeeded();
  await page.screenshot({path:testInfo.outputPath('gateway-pools-phone.png')});
});

}

test('真实项目扫描结果的桌面与手机阅读验收',async({page},testInfo)=>{
  test.skip(!process.env.PRAXISMESH_REVIEW_MAP,'仅在本机明确提供真实只读扫描结果时运行');
  const map=JSON.parse(await readFile(process.env.PRAXISMESH_REVIEW_MAP!,'utf8'));
  const response=await page.request.post('/api/workspaces',{headers,data:{path:map.root,kind:'persistent'}});
  expect(response.status()).toBe(201);
  const workspace=await response.json();
  await page.route(`**/api/workspaces/${workspace.id}/map`,route=>route.fulfill({json:map}));
  const errors:string[]=[];page.on('pageerror',error=>errors.push(error.message));
  await login(page);
  await page.getByLabel('选择工作空间').selectOption(workspace.id);
  await page.getByRole('button',{name:'项目认知',exact:true}).click();
  await expect(page.locator('.project-module')).toHaveCount(map.physical.regions.length);
  await expect(page.locator('.project-modules')).not.toContainText('AgentOS');
  await expect(page.locator('.project-modules')).toContainText('packages/');
  await page.setViewportSize({width:1440,height:1000});
  await page.screenshot({path:testInfo.outputPath('actual-project-desktop.png')});
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:testInfo.outputPath('actual-project-phone.png')});
  expect(errors).toEqual([]);
});
