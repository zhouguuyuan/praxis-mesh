import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

async function fixture(page:Page) {
  const tasks=['a','b'].map(id=>({id:`task-${id}`,workspace_id:'ws',slice_id:`slice-${id}`,goal:`Log task ${id}`,status:'unknown',acceptance:['Inspect deliverables'],created_at:1}));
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
      const data=Buffer.from(stream==='stderr'?'Native error details':'<script>window.untrusted=true</script>\nRaw output');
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

test('real HTTP delivers synthetic batch logs to the browser without auto-accepting the task',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-logs-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    const workspaceResponse=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}});
    expect(workspaceResponse.ok()).toBe(true);
    const workspace=await workspaceResponse.json();
    const taskResponse=await page.request.post('/api/tasks',{headers,data:{workspace_id:workspace.id,goal:'Inspect raw batch output',acceptance:['Verify goal independently'],
      context:JSON.stringify({request:{tier:'sub',payload:{region:{id:'logs-fixture'},files:[]}}})}});
    expect(taskResponse.ok()).toBe(true);
    const task=await taskResponse.json();
    await page.goto(`/?page=tasks&workspace=${workspace.id}&task=${task.id}`);
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'Tasks',exact:true}).click();
    await page.getByLabel('Select Runtime').selectOption('browser-analysis-fixture');
    await page.getByRole('button',{name:'Start execution',exact:true}).click();
    await expect(page.locator('.run-row .badge')).toContainText('Completed');
    await page.getByRole('button',{name:'View raw logs',exact:true}).click();
    const panel=page.getByRole('region',{name:'Raw Run logs',exact:true});
    await expect(panel.getByLabel('stdout raw log')).toContainText('browser-semantic-fixture-');
    await expect(panel.getByLabel('stdout raw log')).toContainText('Synthetic test: local module responsibility');
    await panel.getByLabel('Log stream').selectOption('stderr');
    await expect(panel.getByLabel('stderr raw log')).toContainText('no output in this chunk');
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks.find((row:{id:string})=>row.id===task.id).status).toBe('awaiting_acceptance');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await panel.scrollIntoViewIfNeeded();
    await panel.screenshot({path:testInfo.outputPath('real-batch-logs-phone.png')});
  } finally {await rm(root,{recursive:true,force:true});}
});

test('on-demand read-only logs, separated output streams, safe text display and mobile layout',async({page})=>{
  const reads=await fixture(page);
  expect(reads).toEqual([]);
  await page.getByRole('button',{name:'View raw logs',exact:true}).click();
  const panel=page.getByRole('region',{name:'Raw Run logs',exact:true});
  await expect(panel.getByLabel('stdout raw log')).toContainText('<script>window.untrusted=true</script>');
  expect(await page.evaluate(()=>Object.hasOwn(window,'untrusted'))).toBe(false);
  expect(reads).toEqual([{task:'task-a',stream:'stdout',offset:0,limit:32768}]);
  await expect(panel.getByRole('button',{name:'Read next log chunk'})).toBeDisabled();
  await panel.getByLabel('Log stream').selectOption('stderr');
  await expect(panel.getByLabel('stderr raw log')).toContainText('Native error details');
  expect(reads[1].stream).toBe('stderr');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await panel.getByRole('button',{name:'Close logs'}).click();
  await expect(panel).toHaveCount(0);
});

test('byte-offset paging preserves UTF-8 characters across chunks, and no current output is not mistaken for completion',async({page})=>{
  await fixture(page);
  // Split a real multibyte UTF-8 input across byte-offset pages.
  const bytes=Buffer.from('中文');
  const offsets:number[]=[];
  await page.route('**/logs?**',route=>{
    const offset=Number(new URL(route.request().url()).searchParams.get('offset'));
    offsets.push(offset);
    const data=offset===0?bytes.subarray(0,2):offset===2?bytes.subarray(2):Buffer.alloc(0);
    return route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:true,encoding:'base64',data:data.toString('base64'),offset,next_offset:offset+data.length,eof:offset===6}});
  });
  await page.getByRole('button',{name:'View raw logs',exact:true}).click();
  const panel=page.getByRole('region',{name:'Raw Run logs',exact:true});
  await expect(panel).toContainText('Bytes 0–2');
  await expect(panel.getByLabel('stdout raw log')).not.toContainText('�');
  await panel.getByRole('button',{name:'Read next log chunk'}).click();
  await expect(panel.getByLabel('stdout raw log')).toHaveText('中文');
  await expect(panel).toContainText('Bytes 2–6');
  await panel.getByRole('button',{name:'Read next log chunk'}).click();
  await expect(panel).toContainText('End of log reached; this does not prove task acceptance');
  await expect(panel.getByRole('button',{name:'Read next log chunk'})).toBeDisabled();
  expect(offsets).toEqual([0,2,6]);
  await panel.getByRole('button',{name:'Read again from the start'}).click();
  await expect.poll(()=>offsets.length).toBe(4);
  expect(offsets[3]).toBe(0);
});

test('read errors persist for manual retry; missing logs differ from empty logs',async({page})=>{
  await fixture(page);
  let attempt=0;
  await page.route('**/logs?**',route=>{
    attempt++;
    if(attempt===1)return route.fulfill({status:409,json:{detail:'Cannot safely read this Run log'}});
    return route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:attempt!==2,encoding:'base64',data:'',offset:0,next_offset:0,eof:true}});
  });
  await page.getByRole('button',{name:'View raw logs',exact:true}).click();
  const panel=page.getByRole('region',{name:'Raw Run logs',exact:true});
  await expect(panel.getByRole('alert')).toContainText('Cannot safely read this Run log');
  expect(attempt).toBe(1);
  await panel.getByRole('button',{name:'Retry reading',exact:true}).click();
  await expect(panel).toContainText('no readable stdout log yet');
  await expect(panel.getByLabel('stdout raw log')).toHaveCount(0);
  await panel.getByRole('button',{name:'Read again from the start'}).click();
  await expect(panel.getByLabel('stdout raw log')).toHaveText(' (no output in this chunk)');
});

test('switching tasks closes logs and delayed old responses never write into the new task',async({page})=>{
  await fixture(page);
  let release=()=>{};
  let started=()=>{};
  const pending=new Promise<void>(resolve=>{release=resolve;});
  const entered=new Promise<void>(resolve=>{started=resolve;});
  await page.route('**/logs?**',async route=>{
    started();await pending;
    await route.fulfill({json:{run_id:'run-task-a',stream:'stdout',available:true,encoding:'base64',data:Buffer.from('Old task private log').toString('base64'),offset:0,next_offset:21,eof:true}});
  });
  try {
    await page.getByRole('button',{name:'View raw logs',exact:true}).click();
    await entered;
    await page.locator('.task-row').filter({hasText:'Log task b'}).click();
    await expect(page.locator('.run-panel')).toContainText('Log task b');
    release();
    await expect(page.getByRole('region',{name:'Raw Run logs',exact:true})).toHaveCount(0);
    await expect(page.locator('.run-panel')).not.toContainText('Old task private log');
  } finally {release();}
});
