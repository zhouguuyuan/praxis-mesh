// Real network WS → SDK → temporary PTY; runs only the test echo program, no model calls.
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('explicit PTY, bidirectional input, same-process replay after disconnect and normal exit',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-terminal-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let runId='';
  const socketUrls:string[]=[];
  const received:Array<Record<string,unknown>>=[];
  page.on('websocket',socket=>{
    socketUrls.push(socket.url());
    socket.on('framereceived',frame=>{try {received.push(JSON.parse(String(frame.payload)));}catch{/* Non-JSON frames are reported by the client. */}});
  });
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}})).json();
    const task=await (await page.request.post('/api/tasks',{headers,data:{workspace_id:workspace.id,goal:'Inspect bidirectional native terminal echo',acceptance:['Echo is correct and independently accepted by the caller']}})).json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Tasks',exact:true}).click();
    await page.getByRole('button',{name:/Inspect bidirectional native terminal echo/}).click();
    await page.getByLabel('Select Runtime').selectOption('browser-pty');
    const optIn=page.getByLabel('Explicitly enable native PTY interaction');
    await expect(optIn).toBeEnabled();await expect(optIn).not.toBeChecked();await optIn.check();
    await page.getByRole('button',{name:'Start execution',exact:true}).click();
    await page.getByRole('button',{name:'Open native terminal / replay',exact:true}).click();
    const panel=page.getByRole('region',{name:'Native Run interactive terminal'});
    const rows=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
    runId=rows.runs[0].id;
    await panel.scrollIntoViewIfNeeded();
    await expect(panel).toContainText('Native PTY connected; input enabled');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_READY');
    // Preserve mixed-script input to verify native PTY Unicode round trips.
    await panel.locator('.xterm-helper-textarea').pressSequentially('hello原生');
    await panel.locator('.xterm-helper-textarea').press('Enter');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_1:hello原生');
    expect(received.some(frame=>frame.type==='input_ack'&&frame.complete===true)).toBe(true);
    await page.getByRole('button',{name:'Disconnect terminal without cancelling Run',exact:true}).click();
    await expect(panel).toHaveCount(0);
    const running=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
    expect(running.runs[0].status).toBe('running');
    await page.getByRole('button',{name:'Open native terminal / replay',exact:true}).click();
    await panel.scrollIntoViewIfNeeded();
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_1:hello原生');
    await panel.locator('.xterm-helper-textarea').pressSequentially('second');
    await panel.locator('.xterm-helper-textarea').press('Enter');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_2:second');
    await page.getByRole('button',{name:'Run output',exact:true}).click();
    const readonly=page.getByLabel('Read-only run output; not an interactive shell');
    await readonly.scrollIntoViewIfNeeded();
    await expect(readonly.locator('.xterm-rows')).toContainText('PTY_ECHO_2:second');
    await panel.scrollIntoViewIfNeeded();
    const terminalUrls=socketUrls.filter(url=>url.includes('/terminal'));
    expect(terminalUrls).toHaveLength(2);
    expect(terminalUrls.every(url=>!url.includes('token=')&&!url.includes('browser-integration-test-only'))).toBe(true);
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath('real-pty-phone.png'),fullPage:true});
    await panel.locator('.xterm-helper-textarea').pressSequentially('exit');
    await panel.locator('.xterm-helper-textarea').press('Enter');
    await expect(panel).toContainText('Terminal process ended; this does not prove goal completion');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_DONE');
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks.find((row:{id:string})=>row.id===task.id).status).not.toBe('succeeded');
  } finally {
    if(runId)await page.request.post(`/api/runs/${runId}/cancel`,{headers});
    await rm(root,{recursive:true,force:true});
  }
});
