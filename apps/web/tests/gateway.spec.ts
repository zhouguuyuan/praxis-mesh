import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { createServer } from 'node:http';

const workspace = {id:'fixture-workspace',root:'/fixture/example',kind:'persistent',status:'active',touched_at:1};
const unconfigured = {
  schema:'praxismesh.gateway-view/1',configured:false,url:null,sampled_at:1,status:'disabled',
  health:{status:'error',error:null,active:[],recent:[],usage:[]},
  models:{status:'error',error:null,providers:[],pools:[]},quota:{status:'error',error:null,providers:[]},
};
const snapshot = {
  schema:'praxismesh.gateway-view/1',configured:true,url:'http://127.0.0.1:8000',sampled_at:1700000000,status:'partial',
  health:{status:'error',error:'health read failed',active:[{alias:'supervisor',provider:'anthropic',model:'claude-opus',phase:'Running',elapsed_s:2.4}],recent:[{ts:1700000000,alias:'worker',provider:'openai',model:'gpt-test',status:429,error_class:'rate_limit',latency_s:1.1}],usage:[{provider:'anthropic',requests:4,errors:null,input_tokens:null,output_tokens:120,cache_read_tokens:null,usage_complete:false}]},
  models:{status:'error',error:'Model catalog read failed',providers:[{id:'anthropic',models:['claude-opus']}],pools:[{id:'legacy agentos-primary',targets:[{id:'target-a',model:'claude-opus',provider:'anthropic',agent:'worker'}]}]},
  quota:{status:'error',error:'quota API unavailable',providers:[{id:'anthropic',billing:'subscription',metered:null,windows:[{window:'5h',source:'official_unavailable',stale:false,official_percent:null,used:null,limit:null,remaining:100,reset_in_s:null,fetched_age_s:null}]}]},
};
async function fixture(page: Page, gateway: unknown) {
  await page.route('**/api/**', async route => {
    const url = new URL(route.request().url());
    let body: unknown = {};
    if (url.pathname === '/api/workspaces') body = {workspaces:[workspace]};
    else if (url.pathname === '/api/tasks') body = {tasks:[]};
    else if (url.pathname === '/api/runtimes') body = {runtimes:[{id:'fixture-cli',available:false,reason:'Test fixture; no model execution'}]};
    else if (url.pathname === '/api/events') body = {events:[]};
    else if (url.pathname === '/api/gateway') body = gateway;
    return route.fulfill({status:200,contentType:'application/json',body:JSON.stringify(body)});
  });
}

test('unconfigured gateway offers connection guidance without pretending to be offline', async ({page}) => {
  await fixture(page, unconfigured);
  await page.goto('/?page=gateway');
  await expect(page.getByText('Gateway not connected yet',{exact:true})).toBeVisible();
  await expect(page.getByText('praxismesh serve --gateway-url http://127.0.0.1:8000',{exact:true})).toBeVisible();
  await expect(page.getByText('Offline',{exact:true})).toHaveCount(0);
});

test('partial API failure retains running pools and honestly shows unknown quota', async ({page}) => {
  await fixture(page, snapshot);
  await page.goto('/?page=gateway');
  await expect(page.getByText('Partially available',{exact:true})).toBeVisible();
  await expect(page.getByText('legacy agentos-primary',{exact:true})).toBeVisible();
  await expect(page.getByText('health read failed',{exact:true})).toBeVisible();
  await expect(page.getByText('Official quota unavailable',{exact:true})).toBeVisible();
  await expect(page.getByText('100',{exact:true})).toHaveCount(0);
  await page.getByText('View reported usage',{exact:true}).click();
  await expect(page.getByText('Reported portion only',{exact:true})).toBeVisible();
});

test('complete snapshot fits 390px without horizontal overflow and sends only GET', async ({page}) => {
  const methods: string[] = [];
  const urls: string[] = [];
  page.on('request', request => {
    if (request.url().includes('/api/')) { methods.push(request.method()); urls.push(request.url()); }
  });
  await fixture(page, {...snapshot, status:'online', health:{...snapshot.health, status:'ok', error:null}, models:{...snapshot.models, status:'ok', error:null}, quota:{...snapshot.quota, status:'ok', error:null}});
  await page.setViewportSize({width:390,height:844});
  await page.goto('/?page=gateway');
  await page.getByText('View reported usage',{exact:true}).click();
  await expect(page.getByText('Call attempts',{exact:true})).toBeVisible();
  expect(methods.every(method => method === 'GET')).toBe(true);
  expect(urls.some(url => url.includes('/v1') || url.includes('/chat/completions'))).toBe(false);
  expect(await page.evaluate(() => document.documentElement.scrollWidth <= 390)).toBe(true);
});

// Real browser → Vite → FastAPI → local synthetic gateway; no production gateway or model is contacted.
test('real read-only chain shows running pools without forwarding platform credentials',async({page},testInfo)=>{
  const calls:{path:string;method:string;authorization?:string;cookie?:string}[]=[];
  const server=createServer((req,res)=>{
    calls.push({path:req.url??'',method:req.method??'',authorization:req.headers.authorization,cookie:req.headers.cookie});
    const body=req.url==='/admin/health'?{stats:{active:[],recent:[],by_provider:{}}}
      :req.url==='/admin/model-config'?{running:{providers:[{id:'fixture-channel',models:['fixture-model']}],
        execution_targets:[{id:'fixture-target',provider:'fixture-channel',model:'fixture-model'}],
        model_pools:{'agentos-subordinate':['fixture-target']}},candidate:{private:'not-for-the-page'}}
      :{providers:{'fixture-channel':{billing:'plan',metered:false,windows:[]}},account_pools:{private:'not-for-the-page'}};
    res.writeHead(200,{'Content-Type':'application/json'});res.end(JSON.stringify(body));
  });
  await new Promise<void>((resolve,reject)=>{server.once('error',reject);server.listen(58766,'127.0.0.1',resolve);});
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const response=page.waitForResponse(result=>new URL(result.url()).pathname==='/api/gateway');
    await page.getByRole('button',{name:'Gateway',exact:true}).click();
    const data=await (await response).json();
    expect(data.status).toBe('online');
    expect(JSON.stringify(data)).not.toContain('not-for-the-page');
    await expect(page.locator('.gateway-pool')).toContainText('fixture-model');
    await expect(page.getByText('Unmetered; quota cannot be determined',{exact:true})).toBeVisible();
    expect(calls.map(call=>call.path).sort()).toEqual(['/admin/health','/admin/model-config','/admin/quota']);
    expect(calls.every(call=>call.method==='GET'&&!call.authorization&&!call.cookie)).toBe(true);
    await expect(page.locator('.inspector')).toHaveCount(0);
    await expect(page.getByRole('region',{name:'Actual run activity'})).toHaveCount(0);
    await page.setViewportSize({width:1440,height:1000});
    await page.screenshot({path:testInfo.outputPath('gateway-desktop.png')});
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('gateway-phone.png')});
  } finally {server.closeAllConnections();await new Promise<void>(resolve=>server.close(()=>resolve()));}
});
