// 真实网络 WS → SDK → 临时 PTY；只运行测试回显程序，不调用模型。
import { test, expect } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('显式 PTY、双向输入、断连后同进程回放与正常退出',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-terminal-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  let runId='';
  const socketUrls:string[]=[];
  const received:Array<Record<string,unknown>>=[];
  page.on('websocket',socket=>{
    socketUrls.push(socket.url());
    socket.on('framereceived',frame=>{try {received.push(JSON.parse(String(frame.payload)));}catch{/* 非 JSON 帧由客户端报告。 */}});
  });
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}})).json();
    const task=await (await page.request.post('/api/tasks',{headers,data:{workspace_id:workspace.id,goal:'检查原生终端双向回显',acceptance:['回显正确且由调用方单独验收']}})).json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'任务',exact:true}).click();
    await page.getByRole('button',{name:/检查原生终端双向回显/}).click();
    await page.getByLabel('选择 Runtime').selectOption('browser-pty');
    const optIn=page.getByLabel('显式启用原生 PTY 交互');
    await expect(optIn).toBeEnabled();await expect(optIn).not.toBeChecked();await optIn.check();
    await page.getByRole('button',{name:'开始执行',exact:true}).click();
    await page.getByRole('button',{name:'打开原生终端 / 回放',exact:true}).click();
    const panel=page.getByRole('region',{name:'原生 Run 交互终端'});
    const rows=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
    runId=rows.runs[0].id;
    await panel.scrollIntoViewIfNeeded();
    await expect(panel).toContainText('原生 PTY 已连接，可输入');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_READY');
    await panel.locator('.xterm-helper-textarea').pressSequentially('hello原生');
    await panel.locator('.xterm-helper-textarea').press('Enter');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_1:hello原生');
    expect(received.some(frame=>frame.type==='input_ack'&&frame.complete===true)).toBe(true);
    await page.getByRole('button',{name:'断开终端，不取消 Run',exact:true}).click();
    await expect(panel).toHaveCount(0);
    const running=await (await page.request.get(`/api/tasks/${task.id}/runs`,{headers})).json();
    expect(running.runs[0].status).toBe('running');
    await page.getByRole('button',{name:'打开原生终端 / 回放',exact:true}).click();
    await panel.scrollIntoViewIfNeeded();
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_1:hello原生');
    await panel.locator('.xterm-helper-textarea').pressSequentially('second');
    await panel.locator('.xterm-helper-textarea').press('Enter');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_ECHO_2:second');
    await page.getByRole('button',{name:'运行输出',exact:true}).click();
    const readonly=page.getByLabel('只读运行输出；不是交互式Shell');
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
    await expect(panel).toContainText('终端进程已结束；不代表任务目标完成');
    await expect(panel.locator('.xterm-rows')).toContainText('PTY_DONE');
    const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
    expect(tasks.tasks.find((row:{id:string})=>row.id===task.id).status).not.toBe('succeeded');
  } finally {
    if(runId)await page.request.post(`/api/runs/${runId}/cancel`,{headers});
    await rm(root,{recursive:true,force:true});
  }
});
