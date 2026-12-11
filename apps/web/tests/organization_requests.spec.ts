// 真实浏览器、HTTP 与临时 SQLite；回复由测试程序显式提供，不调用模型。
import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const headers={Authorization:'Bearer browser-integration-test-only'};
async function post(page:Page,path:string,data:unknown,status=201) {
  const response=await page.request.post(`/api${path}`,{headers,data});
  expect(response.status(),await response.text()).toBe(status);
  return response.json();
}
async function read(page:Page,path:string) {
  const response=await page.request.get(`/api${path}`,{headers});
  expect(response.status(),await response.text()).toBe(200);
  return response.json();
}
async function connect(page:Page,workspaceId?:string) {
  await page.goto('/');
  await page.getByRole('button',{name:'设置',exact:true}).click();
  await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
  if(workspaceId) {
    await page.getByLabel('选择工作空间').selectOption(workspaceId);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
  }
}
async function setup(page:Page,root:string) {
  await connect(page);
  const workspace=await post(page,'/workspaces',{path:root,kind:'persistent'});
  const org=await post(page,'/organizations',{name:'持久专业请求',workspace_id:workspace.id});
  const source=await post(page,`/organizations/${org.id}/roles`,{name:'交付职责'});
  const target=await post(page,`/organizations/${org.id}/roles`,{name:'专业职责'});
  const task=await post(page,`/roles/${source.id}/tasks`,{workspace_id:workspace.id,goal:'原任务私有目标',context:'不要复制的私有上下文',constraints:['不要复制的私有约束'],acceptance:['专业意见有来源']});
  const agent=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
  const lease=await post(page,`/agents/${agent.id}/appointments`,{role_id:source.id,ttl:300});
  const execution=await post(page,`/appointments/${lease.id}/claim`,{token:lease.token,task_id:task.id},200);
  await post(page,`/executions/${execution.id}/checkpoint`,{token:lease.token,data:{private:'不要复制的私有成果'}},200);
  await page.getByRole('button',{name:'刷新数据',exact:true}).click();
  await page.getByLabel('选择工作空间').selectOption(workspace.id);
  await page.getByRole('button',{name:'Agent',exact:true}).click();
  const panel=page.getByRole('region',{name:'组织与任职',exact:true});
  await panel.getByRole('button',{name:new RegExp(source.name)}).click();
  return {workspace,org,source,target,task,agent,lease,execution,panel};
}

test('有效执行向空缺职责请求，实际回复跨页面重载及继任继续可读',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-request-browser-'));
  try {
    const {workspace,org,source,target,task,lease,execution,panel}=await setup(page,root);
    await expect(panel.getByText('跨职责请求与实际回复',{exact:true})).toBeVisible();
    await panel.getByText('跨职责请求与实际回复',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'跨职责专业请求'});
    await requests.getByLabel('请求目标职责').selectOption(target.id);
    await requests.getByLabel('明确共享的请求内容').fill('只共享这一条：请核查当前专业证据');
    const sent=page.waitForResponse(response=>response.url().endsWith(`/executions/${execution.id}/requests`));
    await requests.getByRole('button',{name:'保存专业请求，不启动模型',exact:true}).click();
    const created=await (await sent).json();
    expect(created.status).toBe('requested');
    const targetTask=(await read(page,`/roles/${target.id}/tasks`)).tasks.find((item:{id:string})=>item.id===created.target_task_id);
    expect(targetTask).toBeDefined();
    expect(targetTask.slice_id).not.toBe(task.slice_id);
    expect(JSON.stringify(targetTask)).not.toContain('不要复制');
    expect(JSON.stringify(targetTask)).not.toContain(task.goal);
    expect((await read(page,`/roles/${source.id}/tasks`)).tasks.find((item:{id:string})=>item.id===task.id).owner_role_id).toBe(source.id);
    expect((await read(page,`/tasks/${task.id}/runs`)).runs).toEqual([]);
    await requests.getByText(`查看请求 ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText('尚无实际回复');

    const specialist=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const targetLease=await post(page,`/agents/${specialist.id}/appointments`,{role_id:target.id,ttl:300});
    const first=await post(page,`/appointments/${targetLease.id}/claim`,{token:targetLease.token,task_id:created.target_task_id},200);
    await post(page,`/executions/${first.id}/finish`,{token:targetLease.token,status:'blocked'},200);
    await requests.getByRole('button',{name:'读取此请求最新回复',exact:true}).click();
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText('尚无实际回复；目标任务状态：blocked');
    await post(page,`/organization-tasks/${targetTask.id}/requeue`,{reason:'继续核查并明确回复'},200);
    const targetExecution=await post(page,`/appointments/${targetLease.id}/claim`,{token:targetLease.token,task_id:targetTask.id},200);
    const reply=await post(page,`/executions/${targetExecution.id}/reply`,{token:targetLease.token,message_id:created.message_id,content:'持久专业回复：依据测试提供的本地检查记录，证据仍不足。'});
    await requests.getByRole('button',{name:'读取此请求最新回复',exact:true}).click();
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(reply.content);
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(reply.id);
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(specialist.id);
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(`发送时职责：${target.id}`);
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(`执行：${targetExecution.id}`);
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(`任职：${targetLease.id}`);

    await connect(page,workspace.id);
    await panel.getByRole('button',{name:new RegExp(source.name)}).click();
    await expect(panel.getByText('跨职责请求与实际回复',{exact:true})).toBeVisible();
    await panel.getByText('跨职责请求与实际回复',{exact:true}).click();
    await requests.getByText(`查看请求 ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(reply.content);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);

    await post(page,`/appointments/${lease.id}/revoke`,{},200);
    await panel.getByRole('button',{name:'刷新组织状态',exact:true}).click();
    await expect(panel.getByRole('region',{name:'跨职责专业请求'})).toHaveCount(0);
    const revoked=await page.request.post(`/api/executions/${execution.id}/requests/result`,{headers,data:{token:lease.token,request_id:created.request_id}});
    expect(revoked.status()).toBe(403);
    const successor=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const newLease=await post(page,`/agents/${successor.id}/appointments`,{role_id:source.id,ttl:300});
    await post(page,`/appointments/${newLease.id}/claim`,{token:newLease.token,task_id:task.id},200);
    await panel.getByRole('button',{name:'刷新组织状态',exact:true}).click();
    await expect(panel.getByText('跨职责请求与实际回复',{exact:true})).toBeVisible();
    await panel.getByText('跨职责请求与实际回复',{exact:true}).click();
    await requests.getByText(`查看请求 ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'专业请求结果'})).toContainText(reply.content);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);
    expect((await read(page,`/tasks/${targetTask.id}/runs`)).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('专业回复显示发送时职责，不随发送Agent后续切换而改变',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-message-identity-'));
  try {
    const {workspace,org,target,execution,lease,panel}=await setup(page,root);
    const created=await post(page,`/executions/${execution.id}/requests`,{
      token:lease.token,request_id:'historical-sender',target_role_id:target.id,
      content:'核实这条有来源的专业意见',mode:'assistance',
    });
    const specialist=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const appointment=await post(page,`/agents/${specialist.id}/appointments`,{role_id:target.id,ttl:300});
    const senderExecution=await post(page,`/appointments/${appointment.id}/claim`,{
      token:appointment.token,task_id:created.target_task_id,
    },200);
    await post(page,`/executions/${senderExecution.id}/reply`,{
      token:appointment.token,message_id:created.message_id,content:'这条回复属于原专业职责',
    });
    const later=await post(page,`/organizations/${org.id}/roles`,{name:'发送者后来的职责'});
    await post(page,`/agents/${specialist.id}/switch`,{role_id:later.id,ttl:300},200);
    await panel.getByText('跨职责请求与实际回复',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'跨职责专业请求'});
    await requests.getByText(`查看请求 ${created.request_id}`,{exact:true}).click();
    const result=requests.getByRole('region',{name:'专业请求结果'});
    await expect(result).toContainText(`发送时职责：${target.id}`);
    await expect(result).toContainText(`执行：${senderExecution.id}`);
    await expect(result).toContainText(`任职：${appointment.id}`);
    await expect(result).not.toContainText(`发送时职责：${later.id}`);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('已提交但响应丢失时沿用同一请求ID重试，不重复创建目标任务',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-request-retry-'));
  try {
    const {target,task,execution,panel}=await setup(page,root);
    const payloads:unknown[]=[];
    await page.route(`**/api/executions/${execution.id}/requests`,async route=>{
      payloads.push(route.request().postDataJSON());
      if(payloads.length===1) {
        const response=await route.fetch();
        expect(response.status()).toBe(201);
        await route.abort('failed');
      } else await route.continue();
    });
    await expect(panel.getByText('跨职责请求与实际回复',{exact:true})).toBeVisible();
    await panel.getByText('跨职责请求与实际回复',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'跨职责专业请求'});
    await requests.getByLabel('请求目标职责').selectOption(target.id);
    await requests.getByLabel('专业请求模式').selectOption('collaboration');
    await requests.getByLabel('明确共享的请求内容').fill('明确协作范围，不启动原生执行');
    await requests.getByRole('button',{name:'保存专业请求，不启动模型',exact:true}).click();
    await expect(requests.getByRole('alert')).toBeVisible();
    await expect(requests.getByLabel('明确共享的请求内容')).toBeDisabled();
    await requests.getByRole('button',{name:'重试同一专业请求',exact:true}).click();
    await expect(requests.getByRole('alert')).toHaveCount(0);
    expect(payloads).toHaveLength(2);
    expect(payloads[0]).toEqual(payloads[1]);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);
    const saved=await read(page,`/events?workspace_id=${task.workspace_id}&task_id=${task.id}&limit=1000`);
    expect(saved.events.filter((event:{kind:string})=>event.kind==='organization.requested')).toHaveLength(1);
    expect((await read(page,`/tasks/${task.id}/runs`)).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
