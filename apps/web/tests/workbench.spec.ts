// The synthetic HTTP fixture verifies only frontend consumption; it is not acceptance of a real Runtime, model or platform backend.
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
    else if(url.pathname==='/api/runtimes')body={runtimes:[{id:'fixture-cli',available:false,reason:'Test fixture; no model execution'}]};
    else if(url.pathname.endsWith('/map'))body=map;
    else if(url.pathname.endsWith('/map/maintenance'))body={map_present:true,generated_at:1,freshness:'unknown',execution_gate:false,jobs:[]};
    else if(url.pathname.endsWith('/cleanup'))body={jobs:[],source_deletion_supported:false,artifact_deletion_supported:false};
    else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({status:200,contentType:'text/event-stream',body:': fixture\n\n'});
    else body={capabilities:{}};
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

test('disconnection shows actual errors rather than fabricated metrics',async({page})=>{
  await page.route('**/api/**',route=>route.fulfill({status:503,contentType:'application/json',body:JSON.stringify({detail:'Test: platform service unavailable'})}));
  await page.goto('/');
  await expect(page.getByText('Platform disconnected',{exact:true})).toBeVisible();
  await expect(page.getByRole('alert')).toContainText('Test: platform service unavailable');
  await expect(page.getByRole('button',{name:'New task',exact:true})).toBeDisabled();
  await expect(page.getByText('$2.81')).toHaveCount(0);
});

test('the region graph and table come from the same structure, and unknown responsibilities and risks are shown truthfully',async({page},testInfo)=>{
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  await fixture(page);
  await page.setViewportSize({width:1440,height:950});
  await page.goto('/');
  await page.getByRole('button',{name:'Project intelligence',exact:true}).click();
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  await expect(page.getByText('2 regions',{exact:true})).toBeVisible();
  await page.locator('.react-flow__node').filter({hasText:'src'}).click();
  await page.locator('.inspector').getByText('Analysis evidence',{exact:true}).click();
  await expect(page.locator('.inspector')).toContainText('Not specifically assessed; low risk cannot be inferred');
  await expect(page.locator('.inspector')).toContainText('src/module.py');
  await page.screenshot({path:testInfo.outputPath('synthetic-map-dark.png'),fullPage:true});
  await page.getByRole('button',{name:'Table view',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('Structure / responsibility');
  await expect(page.getByRole('table')).toContainText('Click a module to view indexed files');
  await expect(page.getByRole('table')).not.toContainText('unknown');
  await page.getByRole('button',{name:'Switch to light theme'}).click();
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');
  await page.screenshot({path:testInfo.outputPath('synthetic-map-light.png'),fullPage:true});
  expect(errors).toEqual([]);
});

test('semantic regions and static structure stay separate; model dependencies are not static edges',async({page},testInfo)=>{
  const semanticMap={...projectMap,semantic:{...projectMap.semantic,model_understanding:'analyzed',areas:[
    {id:'area-service',name:'Service capability',responsibility:'Synthetic model responsibility summary',region_ids:['r1'],source_paths:['src/module.py'],risks:[{description:'Synthetic risk, unverified',source_paths:['src/module.py']}],evidence:'model_inference',runtime_verified:false},
    {id:'area-checks',name:'Verification capability',responsibility:'Synthetic verification summary',region_ids:['r2'],source_paths:[],risks:[],evidence:'model_inference',runtime_verified:false},
  ],inferred_dependencies:[]}};
  await fixture(page,semanticMap);
  await page.goto('/');
  await page.getByRole('button',{name:'Project intelligence',exact:true}).click();
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  await expect(page.locator('.react-flow__edge')).toHaveCount(1);
  await page.getByRole('button',{name:'Semantic regions',exact:true}).click();
  await expect(page.locator('.graph-shell')).toContainText('Model-inferred responsibility regions and dependencies');
  await expect(page.locator('.react-flow__edge')).toHaveCount(0);
  await page.locator('.inspector').getByText('Analysis evidence',{exact:true}).click();
  await expect(page.locator('.inspector')).toContainText('Synthetic risk, unverified');
  await expect(page.locator('.inspector')).toContainText('src/module.py');
  await expect.poll(async()=>{const node=await page.locator('.react-flow__node').first().boundingBox();const activity=await page.locator('.activity').boundingBox();return !!node&&!!activity&&node.y+node.height<=activity.y;}).toBe(true);
  await page.screenshot({path:testInfo.outputPath('synthetic-semantic-map.png'),fullPage:true});
  await page.getByRole('button',{name:'Table view',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('Service capability');
  await page.getByRole('button',{name:'Physical structure',exact:true}).click();
  await expect(page.getByRole('table')).toContainText('src');
  await expect(page.getByRole('table')).not.toContainText('Service capability');
});

test('single-region graph fits canvas after desktop-to-phone resize',async({page},testInfo)=>{
  const singleMap={...projectMap,physical:{...projectMap.physical,regions:[{...projectMap.physical.regions[0],dependencies:[]}]}};
  await fixture(page,singleMap);
  await page.setViewportSize({width:1440,height:950});
  await page.goto('/');
  await page.getByRole('button',{name:'Project intelligence',exact:true}).click();
  await page.getByRole('button',{name:'Graph',exact:true}).click();
  await expect(page.locator('.react-flow__node')).toHaveCount(1);
  await page.setViewportSize({width:390,height:844});
  await expect.poll(async()=>{
    const graph=await page.getByLabel('Static project region dependency graph').boundingBox();
    const node=await page.locator('.react-flow__node').boundingBox();
    if(!graph||!node)return {graph,node};
    return node.x>=graph.x&&node.x+node.width<=graph.x+graph.width ? 'contained' : {graph,node};
  }).toBe('contained');
  await page.screenshot({path:testInfo.outputPath('single-region-phone.png'),fullPage:true});
  singleMap.physical.regions.push(...['tests','newer'].map((path,index)=>({...singleMap.physical.regions[0],id:`added-${index}`,path})));
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await expect(page.locator('.react-flow__node')).toHaveCount(3);
  await expect.poll(async()=>{
    const graph=await page.getByLabel('Static project region dependency graph').boundingBox();
    const nodes=await page.locator('.react-flow__node').evaluateAll(elements=>elements.map(element=>{const bounds=element.getBoundingClientRect();return {left:bounds.left,right:bounds.right};}));
    return !!graph&&nodes.every(node=>node.left>=graph.x&&node.right<=graph.x+graph.width);
  }).toBe(true);
});

test('tasks awaiting acceptance complete through per-item evidence claims, never automatically from native exit',async({page})=>{
  await fixture(page);
  let status='awaiting_acceptance';
  let evidence:unknown;
  const task={id:'fixture-task',workspace_id:workspace.id,slice_id:'fixture-slice',goal:'Synthetic acceptance goal',acceptance:['Goal regression passes'],created_at:1};
  await page.route('**/api/tasks?**',route=>route.fulfill({json:{tasks:[{...task,status}]}}));
  await page.route('**/api/tasks/fixture-task/runs',route=>route.fulfill({json:{runs:[]}}));
  await page.route('**/api/tasks/fixture-task/complete',route=>{evidence=route.request().postDataJSON().evidence;status='succeeded';return route.fulfill({json:{...task,status}});});
  await page.goto('/');
  await page.getByRole('button',{name:'Tasks',exact:true}).click();
  await page.locator('.task-row').click();
  await expect(page.getByRole('heading',{name:'Submit goal acceptance evidence'})).toBeVisible();
  await expect(page.locator('.run-panel')).toContainText('caller’s acceptance claim');
  await page.getByLabel('Goal regression passes',{exact:true}).fill('Synthetic evidence:fixture:test_behavior');
  await page.getByRole('button',{name:'Submit acceptance claim',exact:true}).click();
  await expect(page.getByRole('heading',{name:'Submit goal acceptance evidence'})).toHaveCount(0);
  expect(evidence).toEqual({'Goal regression passes':'Synthetic evidence:fixture:test_behavior'});
});

test('phone layout has no horizontal page overflow and dialog closes by keyboard',async({page})=>{
  await fixture(page);
  await page.setViewportSize({width:390,height:844});
  await page.goto('/');
  await expect(page.getByText('Local platform connected',{exact:true})).toBeAttached();
  const width=await page.evaluate(()=>({scroll:document.documentElement.scrollWidth,viewport:innerWidth}));
  expect(width.scroll).toBeLessThanOrEqual(width.viewport);
  await page.getByRole('button',{name:'Connect directory',exact:true}).click();
  await expect(page.getByRole('dialog')).toBeVisible();
  await page.keyboard.press('Escape');
  await expect(page.getByRole('dialog')).toHaveCount(0);
});

test('connection form retains failed draft and prevents duplicate pending operations',async({page})=>{
  await fixture(page);
  const added={...workspace,id:'fixture-added',root:'/fixture/added'};
  let attached=false;
  let attempts=0;
  let finish=()=>{};
  const pending=new Promise<void>(resolve=>{finish=resolve;});
  await page.route('**/api/workspaces',async route=>{
    if(route.request().method()==='GET')return route.fulfill({json:{workspaces:attached?[workspace,added]:[workspace]}});
    attempts++;
    if(attempts===1)return route.fulfill({status:400,json:{detail:'Test: directory temporarily unavailable'}});
    await pending;
    attached=true;
    return route.fulfill({status:201,json:added});
  });
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Connect directory',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'Connect workspace',exact:true});
    const path=dialog.getByLabel('Absolute local path');
    await path.fill('   ');
    await expect(dialog.getByRole('button',{name:'Register persistent workspace',exact:true})).toBeDisabled();
    await path.fill(added.root);
    await dialog.getByRole('button',{name:'Register persistent workspace',exact:true}).click();
    await expect(dialog.getByRole('alert')).toContainText('Test: directory temporarily unavailable');
    await expect(path).toHaveValue(added.root);
    await page.keyboard.press('Escape');
    await page.getByRole('button',{name:'Connect directory',exact:true}).click();
    await expect(dialog.getByRole('alert')).toHaveCount(0);
    await expect(path).toHaveValue(added.root);
    await dialog.getByRole('button',{name:'Register persistent workspace',exact:true}).click();
    await expect(dialog.getByRole('button',{name:'Registering…',exact:true})).toBeDisabled();
    await expect(path).toBeDisabled();
    await page.keyboard.press('Escape');
    await expect(dialog).toBeVisible();
    await expect.poll(()=>attempts).toBe(2);
    finish();
    await expect(dialog).toHaveCount(0);
    await expect(page.getByLabel('Select workspace')).toHaveValue(added.id);
    expect(attempts).toBe(2);
  } finally {finish();}
});
