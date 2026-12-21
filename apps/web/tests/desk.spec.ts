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
