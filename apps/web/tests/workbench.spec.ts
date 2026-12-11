// 合成 HTTP 夹具只验证前端消费，不作为真实 Runtime、模型或平台后端验收。
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';

const workspace = {id:'fixture-workspace',root:'/fixture/example',kind:'persistent',status:'active',touched_at:1};
const projectMap = {
  schema:'agentos.project-map/1',root:'/fixture/example',generated_at:1,status:'complete',
  physical:{files:[{id:'f1',path:'src/module.py',region_id:'r1',language:'python',analysis:{status:'analyzed'}}],regions:[
    {id:'r1',path:'src',responsibility:null,understanding:'unknown',file_ids:['f1'],dependencies:['r2'],entries:[],tests:[],risk_assessment:'unknown'},
    {id:'r2',path:'tests',responsibility:null,understanding:'unknown',file_ids:[],dependencies:[],entries:[],tests:[],risk_assessment:'unknown'},
  ]},
  semantic:{model_understanding:'unknown',evidence:'static_only',runtime_verified:false},
  operational:{runtime_status:'unknown',commands_executed:false},
};
async function fixture(page:Page, map:unknown=projectMap) {
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:[workspace]};
    else if(url.pathname==='/api/tasks')body={tasks:[]};
    else if(url.pathname==='/api/runtimes')body={runtimes:[{id:'fixture-cli',available:false,reason:'测试夹具，不执行模型'}]};
    else if(url.pathname.endsWith('/map'))body=map;
    else if(url.pathname.endsWith('/map/maintenance'))body={map_present:true,generated_at:1,freshness:'unknown',execution_gate:false,jobs:[]};
    else if(url.pathname.endsWith('/cleanup'))body={jobs:[],source_deletion_supported:false,artifact_deletion_supported:false};
    else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({status:200,contentType:'text/event-stream',body:': fixture\n\n'});
    else body={capabilities:{}};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

test('断开连接显示实际错误而不是虚构指标',async({page})=>{
  await page.route('**/api/**',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'测试：平台服务不可用'})}));
  await page.goto('/');
  await expect(page.getByText('平台未连接',{exact:true})).toBeVisible();
  await expect(page.getByRole('alert')).toContainText('测试：平台服务不可用');
  await expect(page.getByRole('button',{name:'新任务',exact:true})).toBeDisabled();
  await expect(page.getByText('$2.81')).toHaveCount(0);
});

test('区域图和表格来自同一结构，职责与风险未知如实显示',async({page},testInfo)=>{
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  await fixture(page);
  await page.setViewportSize({width:1440,height:950});
  await page.goto('/');
  await page.getByRole('button',{name:'项目认知',exact:true}).click();
  await page.getByRole('button',{name:'关系图',exact:true}).click();
  await expect(page.getByText('2 个区域',{exact:true})).toBeVisible();
  await page.locator('.react-flow__node').filter({hasText:'src'}).click();
  await page.locator('.inspector').getByText('分析依据',{exact:true}).click();
  await expect(page.locator('.inspector')).toContainText('尚未专项评估，不能据此判断低风险');
  await expect(page.locator('.inspector')).toContainText('src/module.py');
  await page.screenshot({path:testInfo.outputPath('synthetic-map-dark.png'),fullPage:true});
  await page.getByRole('button',{name:'表格视图',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('结构 / 职责');
  await expect(page.getByRole('table')).toContainText('点击模块查看已收录文件');
  await expect(page.getByRole('table')).not.toContainText('unknown');
  await page.getByRole('button',{name:'切换浅色主题'}).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');
  await page.screenshot({path:testInfo.outputPath('synthetic-map-light.png'),fullPage:true});
  expect(errors).toEqual([]);
});

test('语义区划与静态结构分层，模型依赖不冒充静态关系',async({page},testInfo)=>{
  const semanticMap={...projectMap,semantic:{...projectMap.semantic,model_understanding:'analyzed',areas:[
    {id:'area-service',name:'服务能力',responsibility:'合成模型职责摘要',region_ids:['r1'],source_paths:['src/module.py'],risks:[{description:'合成风险，未验证',source_paths:['src/module.py']}],evidence:'model_inference',runtime_verified:false},
    {id:'area-checks',name:'验证能力',responsibility:'合成验证摘要',region_ids:['r2'],source_paths:[],risks:[],evidence:'model_inference',runtime_verified:false},
  ],inferred_dependencies:[]}};
  await fixture(page,semanticMap);
  await page.goto('/');
  await page.getByRole('button',{name:'项目认知',exact:true}).click();
  await page.getByRole('button',{name:'关系图',exact:true}).click();
  await expect(page.locator('.react-flow__edge')).toHaveCount(1);
  await page.getByRole('button',{name:'语义区划',exact:true}).click();
  await expect(page.locator('.graph-shell')).toContainText('模型推断的职责区划与依赖');
  await expect(page.locator('.react-flow__edge')).toHaveCount(0);
  await page.locator('.inspector').getByText('分析依据',{exact:true}).click();
  await expect(page.locator('.inspector')).toContainText('合成风险，未验证');
  await expect(page.locator('.inspector')).toContainText('src/module.py');
  await expect.poll(async()=>{const node=await page.locator('.react-flow__node').first().boundingBox();const activity=await page.locator('.activity').boundingBox();return !!node&&!!activity&&node.y+node.height<=activity.y;}).toBe(true);
  await page.screenshot({path:testInfo.outputPath('synthetic-semantic-map.png'),fullPage:true});
  await page.getByRole('button',{name:'表格视图',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('服务能力');
  await page.getByRole('button',{name:'物理结构',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('src');
  await expect(page.getByRole('table')).not.toContainText('服务能力');
});

test('单区域图在桌面切换手机后完整适配画布',async({page},testInfo)=>{
  const singleMap={...projectMap,physical:{...projectMap.physical,regions:[{...projectMap.physical.regions[0],dependencies:[]}]}};
  await fixture(page,singleMap);
  await page.setViewportSize({width:1440,height:950});
  await page.goto('/');
  await page.getByRole('button',{name:'项目认知',exact:true}).click();
  await page.getByRole('button',{name:'关系图',exact:true}).click();
  await expect(page.locator('.react-flow__node')).toHaveCount(1);
  await page.setViewportSize({width:390,height:844});
  await expect.poll(async()=>{
    const graph=await page.getByLabel('项目区域静态依赖关系图').boundingBox();
    const node=await page.locator('.react-flow__node').boundingBox();
    if(!graph||!node)return {graph,node};
    return node.x>=graph.x&&node.x+node.width<=graph.x+graph.width ? 'contained' : {graph,node};
  }).toBe('contained');
  await page.screenshot({path:testInfo.outputPath('single-region-phone.png'),fullPage:true});
  singleMap.physical.regions.push(...['tests','newer'].map((path,index)=>({...singleMap.physical.regions[0],id:`added-${index}`,path})));
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  await expect(page.locator('.react-flow__node')).toHaveCount(3);
  await expect.poll(async()=>{
    const graph=await page.getByLabel('项目区域静态依赖关系图').boundingBox();
    const nodes=await page.locator('.react-flow__node').evaluateAll(elements=>elements.map(element=>{const bounds=element.getBoundingClientRect();return {left:bounds.left,right:bounds.right};}));
    return !!graph&&nodes.every(node=>node.left>=graph.x&&node.right<=graph.x+graph.width);
  }).toBe(true);
});

test('等待验收任务由逐项证据声明完成，不凭原生退出自动完成',async({page})=>{
  await fixture(page);
  let status='awaiting_acceptance';
  let evidence:unknown;
  const task={id:'fixture-task',workspace_id:workspace.id,slice_id:'fixture-slice',goal:'合成验收目标',acceptance:['目标回归通过'],created_at:1};
  await page.route('**/api/tasks?**',route=>route.fulfill({json:{tasks:[{...task,status}]}}));
  await page.route('**/api/tasks/fixture-task/runs',route=>route.fulfill({json:{runs:[]}}));
  await page.route('**/api/tasks/fixture-task/complete',route=>{evidence=route.request().postDataJSON().evidence;status='succeeded';return route.fulfill({json:{...task,status}});});
  await page.goto('/');
  await page.getByRole('button',{name:'任务',exact:true}).click();
  await page.locator('.task-row').click();
  await expect(page.getByRole('heading',{name:'提交目标验收证据'})).toBeVisible();
  await expect(page.locator('.run-panel')).toContainText('调用方验收声明');
  await page.getByLabel('目标回归通过',{exact:true}).fill('合成证据：fixture:test_behavior');
  await page.getByRole('button',{name:'提交验收声明',exact:true}).click();
  await expect(page.getByRole('heading',{name:'提交目标验收证据'})).toHaveCount(0);
  expect(evidence).toEqual({'目标回归通过':'合成证据：fixture:test_behavior'});
});

test('手机布局无页面水平溢出且弹窗可用键盘关闭',async({page})=>{
  await fixture(page);
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');
  await expect(page.getByText('本机平台已连接',{exact:true})).toBeAttached();
  const width=await page.evaluate(()=>({scroll:document.documentElement.scrollWidth,viewport:innerWidth}));
  expect(width.scroll).toBeLessThanOrEqual(width.viewport);
  await page.getByRole('button',{name:'接入目录',exact:true}).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('接入表单保留失败草稿，提交期间禁止重复操作',async({page})=>{
  await fixture(page);
  const added={...workspace,id:'fixture-added',root:'/fixture/added'};
  let attached=false;
  let attempts=0;
  let finish=()=>{};
  const pending=new Promise<void>(resolve=>{finish=resolve;});
  await page.route('**/api/workspaces',async route=>{
    if(route.request().method()==='GET')return route.fulfill({json:{workspaces:attached?[workspace,added]:[workspace]}});
    attempts++;
    if(attempts===1)return route.fulfill({status:400,json:{detail:'测试：目录暂时不可用'}});
    await pending;
    attached=true;
    return route.fulfill({status:201,json:added});
  });
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'接入目录',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'接入工作空间',exact:true});
    const path=dialog.getByLabel('本机绝对路径');
    await path.fill('   ');
    await expect(dialog.getByRole('button',{name:'登记持久工作空间',exact:true})).toBeDisabled();
    await path.fill(added.root);
    await dialog.getByRole('button',{name:'登记持久工作空间',exact:true}).click();
    await expect(dialog.getByRole('alert')).toContainText('测试：目录暂时不可用');
    await expect(path).toHaveValue(added.root);
    await page.keyboard.press('Escape');
    await page.getByRole('button',{name:'接入目录',exact:true}).click();
    await expect(dialog.getByRole('alert')).toHaveCount(0);
    await expect(path).toHaveValue(added.root);
    await dialog.getByRole('button',{name:'登记持久工作空间',exact:true}).click();
    await expect(dialog.getByRole('button',{name:'登记中…',exact:true})).toBeDisabled();
    await expect(path).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeVisible();
    await expect.poll(()=>attempts).toBe(2);
    finish();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByLabel('选择工作空间')).toHaveValue(added.id);
    expect(attempts).toBe(2);
  } finally {finish();}
});
