import { test, expect, type Page } from '@playwright/test';

async function desk(page:Page) {
  const now=Math.floor(Date.now()/1000);
  const tasks=['核对发布清单与权限','同步组件文档','检查多语言布局','整理设计资源'].map((goal,i)=>({
    id:`task-${i}`,goal,workspace_id:'demo',status:['pending','running','awaiting_acceptance','done'][i],created_at:now-i*86400,acceptance:['查看结果'],
  }));
  const run={id:'r1',task_id:'task-1',runtime:'orchestra',status:'running',created_at:now-35};
  const target={id:'local-editor',model:'Editor',channel:'native',task_supported:true,available:true};
  const calls:string[]=[];
  const routes:Record<string,unknown>={
    '/workspaces':{workspaces:[{id:'demo',root:'/projects/Atlas Studio',kind:'persistent',status:'active'},
      ...Array.from({length:50},(_,i)=>({id:`test-${i}`,root:`/labs/design-${i}`,kind:'temporary',status:'active'}))]},
    '/runtimes':{runtimes:[{id:'orchestra',available:true}]},'/tasks':{tasks},'/events':{events:[]},
    '/automation/jobs':{jobs:[{id:'job',enabled:false,config:{goal:'同步组件文档'},trigger_kind:'manual'}]},
    '/automation/jobs/job/triggers':{triggers:[{id:'trigger',state:'dispatched',task_id:'task-1',run_id:'r1'}]},
    '/workspaces/demo/runs':{runs:[run]},'/tasks/task-1/runs':{runs:[run]},'/tasks/task-0/runs':{runs:[]},
    '/tasks/task-1/runs/r1/logs':{available:true,data:btoa('sample output'),offset:0,next_offset:13,eof:true},
    '/system/resources':{sampled_at:now,status:'OK',io_status:'UNKNOWN',leases:2,cpu_available:9,effective_cpu:16,cpu_busy_units:4.7,
      cpu_committed:2,memory_units:17,quantum_mb:256,ram_floor_mb:2048,memory_available_mb:6870,memory_committed_mb:1024,memory_hole_mb:366,
      swap_used_pct:8,memory_pressure_full_avg10:null,io_pressure_full_avg10:null},
    '/gateway':{schema:'praxismesh.gateway-view/1',configured:true,status:'online',sampled_at:now,health:{status:'ok',active:[],recent:[],usage:[]},
      models:{status:'ok',providers:[],pools:[{id:'agentos-superior',targets:[target]},{id:'agentos-subordinate',targets:[{...target,id:'helper',model:'Helper'}]}]},quota:{status:'ok',providers:[]}},
    '/plugins/orchestra/execution-targets':{targets:[target],source:'running',executed:false},
  };
  await page.route('**/api/**',route=>{
    const req=route.request();
    if(req.method()!=='GET'||new URL(req.url()).origin!==new URL(page.url()).origin) calls.push(req.method());
    const path=new URL(req.url()).pathname.slice(4);
    if(path==='/events'&&new URL(req.url()).searchParams.get('task_id')==='task-1'){
      return route.fulfill({json:{events:[{seq:1,workspace_id:'demo',task_id:'task-1',run_id:'r1',kind:'run.started',created_at:now,payload:{detail:'sample detail'}}]}});
    }
    if(path.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': ready\n\n'});
    return route.fulfill({json:routes[path]??{}});
  });
  await page.goto('/');
  await expect(page.locator('.capacity-pair')).toContainText('4.25');
  await expect(page.locator('.model-panel')).toContainText('Editor');
  await expect(page.getByRole('region',{name:'最近运行'})).toContainText('模型调度');
  expect(await page.locator('body').ariaSnapshot()).not.toMatch(/orchestra|machinepilot/i);
  return calls;
}

test('首页、运行日志与选择执行目标之间保持任务作用域，不自动派工',async({page},info)=>{
  await page.setViewportSize({width:1440,height:960});
  const calls=await desk(page);
  await page.screenshot({path:info.outputPath('desk.png')});
  await page.getByRole('region',{name:'最近运行'}).getByRole('button',{name:/同步组件文档/}).click();
  await expect(page.getByRole('region',{name:'Run 原始日志'})).toContainText('sample output');
  await page.locator('nav [data-page=overview]').click();
  await page.locator('.task-row').filter({hasText:'核对发布清单'}).click();
  await page.locator('nav [data-page=gateway]').click();
  await page.getByRole('button',{name:'执行目标',exact:true}).click();
  await page.getByRole('button',{name:'用于当前任务'}).click();
  await expect(page.getByLabel('选择 Runtime')).toHaveValue('orchestra');
  await expect(page.getByRole('option',{name:'模型调度',exact:true})).toHaveCount(1);
  expect(await page.locator('.run-panel').ariaSnapshot()).not.toMatch(/orchestra|machinepilot/i);
  await expect(page.getByLabel('执行目标',{exact:true})).toHaveValue('local-editor');
  await expect(page.locator('.run-panel')).toContainText('核对发布清单');
  await expect(page.locator('.run-logs')).toHaveCount(0);
  await page.locator('.day-bars>span').last().focus();
  await expect(page.getByRole('tooltip')).toContainText('1 项');
  await page.locator('.status-options button').first().click();
  await expect(page.locator('.task-row')).toHaveCount(1);
  expect(calls).toEqual([]);
});

test('自动化、任务运行、活动、调度与算力共享任务；刷新可定位日志，切空间清除',async({page},info)=>{
  const calls=await desk(page);
  await page.locator('nav [data-page=automation]').click();
  await page.getByRole('button',{name:'查看触发记录'}).click();
  await page.getByRole('button',{name:'打开运行日志'}).click();
  const context=page.getByRole('group',{name:'当前任务上下文'});
  const logs=page.getByRole('region',{name:'Run 原始日志'});
  await expect(logs).toContainText('sample output');
  await expect(page).toHaveURL(/task=task-1&run=r1/);
  await page.reload();
  await expect(logs).toContainText('sample output');
  await context.getByText('任务运行').click();
  await page.getByRole('region',{name:'当前任务的运行'}).getByRole('button',{name:/r1/}).click();
  await expect(logs).toBeVisible();
  await page.getByRole('button',{name:'关闭日志'}).click();
  await expect(page).not.toHaveURL(/run=/);
  await context.getByText('全机算力').click();
  await expect(page.locator('.capacity-detail')).toBeVisible();
  await page.getByRole('button',{name:'实时活动'}).click();
  const activity=page.getByRole('region',{name:'真实运行活动'});
  await expect(activity.locator('pre')).toHaveCount(0);
  await activity.getByText('原始记录').click();
  await expect(activity.locator('pre')).toContainText('sample detail');
  await activity.getByText('打开运行日志').click();
  await expect(logs).toContainText('sample output');
  await context.getByText('选目标').click();
  await expect(page).toHaveURL(/view=targets/);
  await page.reload();
  await expect(page.getByText('用于当前任务')).toBeVisible();
  await page.setViewportSize({width:320,height:680});
  await expect(context).toContainText('同步组件文档');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await page.screenshot({path:info.outputPath('task-context.png')});
  await page.goBack();
  await expect(logs).toContainText('sample output');
  await context.getByText('任务运行').click();
  await page.getByText('查看整个工作空间').click();
  await expect(context).toHaveCount(0);
  await page.getByRole('region',{name:'最近运行'}).getByRole('button',{name:/同步组件文档/}).click();
  await expect(logs).toBeVisible();
  await page.getByLabel('选择工作空间').selectOption('test-1');
  await expect(page).not.toHaveURL(/task=|run=/);
  await expect(context).toHaveCount(0);
  await expect(logs).toHaveCount(0);
  expect(calls).toEqual([]);
});

test('首页待跟进按状态进入筛选后的任务列表，搜索按状态和验收条件找任务',async({page})=>{
  const calls=await desk(page);
  const follow=page.getByRole('region',{name:'待跟进'});
  // 夹具状态：待执行、运行中、等待验收各 1 项，已完成不计；等待验收排在最前，且不重复列出任务行。
  const chips=follow.locator('.follow-status button');
  await expect(chips).toHaveText([/等待目标验收\s*1/,/运行中\s*1/,/待执行\s*1/]);
  await expect(follow.locator('.desk-row')).toHaveCount(0);
  await chips.first().click();
  await expect(page).toHaveURL(/page=tasks/);
  await expect(page.getByLabel('任务状态',{exact:true})).toHaveValue('awaiting_acceptance');
  await expect(page.locator('.task-row')).toHaveCount(1);
  await page.goBack();
  await page.keyboard.press('Control+k');
  const dialog=page.getByRole('dialog');
  await dialog.getByRole('searchbox').fill('等待');
  const result=dialog.locator('.finder-list button');
  await expect(result).toHaveCount(1);
  await expect(result).toContainText('检查多语言布局');
  await dialog.getByRole('searchbox').fill('查看结果');
  await expect(result.first()).toContainText('核对发布清单');
  await expect(result).toHaveCount(4);
  await page.keyboard.press('Escape');
  await page.setViewportSize({width:320,height:680});
  await page.getByRole('button',{name:'展开导航'}).click();
  await page.locator('nav [data-page=overview]').click();
  await expect(follow).toBeVisible();
  for(const chip of await follow.locator('.follow-status button').all())expect(await chip.evaluate(e=>e.getBoundingClientRect().height)).toBeGreaterThanOrEqual(44);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect(calls).toEqual([]);
});

test('失配运行链接不请求其他任务的日志',async({page})=>{
  const calls=await desk(page);
  const logs:string[]=[];
  page.on('request',req=>{if(req.url().includes('/logs'))logs.push(req.url());});
  await page.goto('/?page=tasks&workspace=demo&task=task-0&run=r1');
  await expect(page.getByRole('alert')).toContainText('此运行不属于当前任务');
  expect(logs).toEqual([]);
  expect(calls).toEqual([]);
});

test('手机可切换主题、查看未知压力并跨目录搜索',async({page},info)=>{
  await page.setViewportSize({width:390,height:844});
  await desk(page);
  await page.getByLabel('切换浅色主题').click();
  await page.screenshot({path:info.outputPath('phone.png'),fullPage:true});
  await expect(page.locator('.banner-tools button').last()).toHaveCSS('color','rgb(255, 255, 255)');
  await page.setViewportSize({width:320,height:640});
  for(const button of await page.locator('.banner-tools button').all()){
    await expect(button).toBeInViewport({ratio:1});
    expect(await button.evaluate(e=>e.clientHeight>=44&&e.scrollWidth<=e.clientWidth)).toBe(true);
  }
  await page.setViewportSize({width:390,height:844});
  await expect(page.locator('html')).toHaveAttribute('data-theme','light');
  await page.getByRole('button',{name:'展开导航'}).click();
  await page.locator('nav [data-page=resources]').click();
  await expect(page.getByLabel('展开导航')).toBeVisible();
  await expect(page.locator('.capacity-detail')).toContainText('内存 PSI未知');
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  expect(await page.locator('body').innerText()).not.toMatch(/orchestra|machinepilot/i);
  await page.keyboard.press('Control+k');
  await page.getByRole('searchbox').fill('design-49');
  await page.keyboard.press('Enter');
  await expect(page.locator('h1')).toHaveText('design-49');
  await expect(page).toHaveURL(/workspace=test-49/);
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
});
