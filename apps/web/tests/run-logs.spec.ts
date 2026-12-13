import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

async function fixture(page:Page) {
  const tasks=['a','b'].map(id=>({id:`task-${id}`,workspace_id:'ws',slice_id:`slice-${id}`,goal:`日志任务 ${id}`,status:'unknown',acceptance:['检查产物'],created_at:1}));
  const reads:Array<{task:string;stream:string;offset:number;limit:number}>=[];
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:[{id:'ws',root:'/fixture/logs',kind:'persistent',status:'active',touched_at:1}]};
    else if(url.pathname==='/api/tasks')body={tasks};
    else if(url.pathname==='/api/runtimes')body={runtimes:[]};
    else if(url.pathname.endsWith('/runs'))body={runs:[{id:`run-${url.pathname.split('/')[3]}`,runtime:'fixture',status:'unknown',process_exit_code:0,result:{}}]};
    else if(url.pathname.endsWith('/logs')) {
      const stream=url.searchParams.get('stream')!;
      const offset=Number(url.searchParams.get('offset'));
      reads.push({task:url.pathname.split('/')[3],stream,offset,limit:Number(url.searchParams.get('limit'))});
      const data=Buffer.from(stream==='stderr'?'原生错误详情':'<script>window.untrusted=true</script>\n原始输出');
      body={run_id:'run-task-a',stream,available:true,data:data.toString('base64'),encoding:'base64',offset,next_offset:offset+data.length,eof:true};
    }
    else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    await route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws&task=task-a');
  await expect(page.locator('.run-row')).toContainText('run-task-a');
  return reads;
}

test('真实HTTP到合成批处理日志进入浏览器，不自动验收任务',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-logs-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    const workspaceResponse=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}});
    expect(workspaceResponse.ok()).toBe(true);
    const workspace=await workspaceResponse.json();
    const taskResponse=await page.request.post('/api/tasks',{headers,data:{workspace_id:workspace.id,goal:'检查批处理原始输出',acceptance:['单独核验目标'],
      context:JSON.stringify({request:{tier:'sub',payload:{region:{id:'logs-fixture'},files:[]}}})}});
    expect(taskResponse.ok()).toBe(true);
    const task=await taskResponse.json();
    await page.goto(`/?page=tasks&workspace=${workspace.id}&task=${task.id}`);
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'任务',exact:true}).click();
    await page.getByLabel('选择 Runtime').selectOption('browser-analysis-fixture');
    await page.getByRole('button',{name:'开始执行',exact:true}).click();
    await expect(page.locator('.run-row .badge')).toContainText('已完成');
    await page.getByRole('button',{name:'查看原始日志',exact:true}).click();
    const panel=page.getByRole('region',{name:'Run 原始日志',exact:true});
    await expect(panel.getByLabel('stdout 原始日志')).toContainText('browser-semantic-fixture-');
    await expect(panel.getByLabel('stdout 原始日志')).toContainText('合成测试：局部模块职责');
    await panel.getByLabel('日志输出流').selectOption('stderr');
    await expect(panel.getByLabel('stderr 原始日志')).toContainText('此段没有输出');
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks.find((row:{id:string})=>row.id===task.id).status).toBe('awaiting_acceptance');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await panel.scrollIntoViewIfNeeded();
    await panel.screenshot({path:testInfo.outputPath('real-batch-logs-phone.png')});
  } finally {await rm(root,{recursive:true,force:true});}
});

test('按需只读日志、区分输出流、安全展示文本和手机布局',async({page})=>{
  const reads=await fixture(page);
  expect(reads).toEqual([]);
  await page.getByRole('button',{name:'查看原始日志',exact:true}).click();
  const panel=page.getByRole('region',{name:'Run 原始日志',exact:true});
  await expect(panel.getByLabel('stdout 原始日志')).toContainText('<script>window.untrusted=true</script>');
  expect(await page.evaluate(()=>Object.hasOwn(window,'untrusted'))).toBe(false);
  expect(reads).toEqual([{task:'task-a',stream:'stdout',offset:0,limit:32768}]);
  await expect(panel.getByRole('button',{name:'读取后续日志'})).toBeDisabled();
  await panel.getByLabel('日志输出流').selectOption('stderr');
  await expect(panel.getByLabel('stderr 原始日志')).toContainText('原生错误详情');
  expect(reads[1].stream).toBe('stderr');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await panel.getByRole('button',{name:'关闭日志'}).click();
  await expect(panel).toHaveCount(0);
});

test('字节偏移分页并保留跨块UTF-8字符，当前无输出不误判结束',async({page})=>{
  await fixture(page);
  const bytes=Buffer.from('中文');
  const offsets:number[]=[];
  await page.route('**/logs?**',route=>{
    const offset=Number(new URL(route.request().url()).searchParams.get('offset'));
    offsets.push(offset);
    const data=offset===0?bytes.subarray(0,2):offset===2?bytes.subarray(2):Buffer.alloc(0);
    return route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:true,encoding:'base64',data:data.toString('base64'),offset,next_offset:offset+data.length,eof:offset===6}});
  });
  await page.getByRole('button',{name:'查看原始日志',exact:true}).click();
  const panel=page.getByRole('region',{name:'Run 原始日志',exact:true});
  await expect(panel).toContainText('字节 0–2');
  await expect(panel.getByLabel('stdout 原始日志')).not.toContainText('�');
  await panel.getByRole('button',{name:'读取后续日志'}).click();
  await expect(panel.getByLabel('stdout 原始日志')).toHaveText('中文');
  await expect(panel).toContainText('字节 2–6');
  await panel.getByRole('button',{name:'读取后续日志'}).click();
  await expect(panel).toContainText('已到日志末尾，不代表任务验收通过');
  await expect(panel.getByRole('button',{name:'读取后续日志'})).toBeDisabled();
  expect(offsets).toEqual([0,2,6]);
  await panel.getByRole('button',{name:'从头重新读取'}).click();
  await expect.poll(()=>offsets.length).toBe(4);
  expect(offsets[3]).toBe(0);
});

test('读取失败明确保留并手动重试，缺失与空日志区分',async({page})=>{
  await fixture(page);
  let attempt=0;
  await page.route('**/logs?**',route=>{
    attempt++;
    if(attempt===1)return route.fulfill({status:409,json:{detail:'无法安全读取此 Run 日志'}});
    return route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:attempt!==2,encoding:'base64',data:'',offset:0,next_offset:0,eof:true}});
  });
  await page.getByRole('button',{name:'查看原始日志',exact:true}).click();
  const panel=page.getByRole('region',{name:'Run 原始日志',exact:true});
  await expect(panel.getByRole('alert')).toContainText('无法安全读取此 Run 日志');
  expect(attempt).toBe(1);
  await panel.getByRole('button',{name:'重试读取',exact:true}).click();
  await expect(panel).toContainText('尚无可读取的 stdout 日志');
  await expect(panel.getByLabel('stdout 原始日志')).toHaveCount(0);
  await panel.getByRole('button',{name:'从头重新读取'}).click();
  await expect(panel.getByLabel('stdout 原始日志')).toHaveText('（此段没有输出）');
});

test('切换任务关闭日志，延迟旧响应不写到新任务',async({page})=>{
  await fixture(page);
  let release=()=>{};
  let started=()=>{};
  const pending=new Promise<void>(resolve=>{release=resolve;});
  const entered=new Promise<void>(resolve=>{started=resolve;});
  await page.route('**/logs?**',async route=>{
    started();await pending;
    await route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:true,encoding:'base64',data:Buffer.from('旧任务私有日志').toString('base64'),offset:0,next_offset:21,eof:true}});
  });
  try {
    await page.getByRole('button',{name:'查看原始日志',exact:true}).click();
    await entered;
    await page.locator('.task-row').filter({hasText:'日志任务 b'}).click();
    await expect(page.locator('.run-panel')).toContainText('日志任务 b');
    release();
    await expect(page.getByRole('region',{name:'Run 原始日志',exact:true})).toHaveCount(0);
    await expect(page.locator('.run-panel')).not.toContainText('旧任务私有日志');
  } finally {release();}
});
