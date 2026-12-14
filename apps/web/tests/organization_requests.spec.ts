// Real browser, HTTP and temporary SQLite; replies are provided explicitly by the test program, no model calls.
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
  await page.getByRole('button',{name:'Settings',exact:true}).click();
  await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
  await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
  if(workspaceId) {
    await page.getByLabel('Select workspace').selectOption(workspaceId);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
  }
}
async function setup(page:Page,root:string) {
  await connect(page);
  const workspace=await post(page,'/workspaces',{path:root,kind:'persistent'});
  const org=await post(page,'/organizations',{name:'Persistent specialist request',workspace_id:workspace.id});
  const source=await post(page,`/organizations/${org.id}/roles`,{name:'Delivery responsibility'});
  const target=await post(page,`/organizations/${org.id}/roles`,{name:'Specialist responsibility'});
  const task=await post(page,`/roles/${source.id}/tasks`,{workspace_id:workspace.id,goal:'Original task private goal',context:'Private context not to copy',constraints:['Private constraints not to copy'],acceptance:['Specialist opinion has sources']});
  const agent=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
  const lease=await post(page,`/agents/${agent.id}/appointments`,{role_id:source.id,ttl:300});
  const execution=await post(page,`/appointments/${lease.id}/claim`,{token:lease.token,task_id:task.id},200);
  await post(page,`/executions/${execution.id}/checkpoint`,{token:lease.token,data:{private:'Private deliverable not to copy'}},200);
  await page.getByRole('button',{name:'Refresh data',exact:true}).click();
  await page.getByLabel('Select workspace').selectOption(workspace.id);
  await page.getByRole('button',{name:'Agent',exact:true}).click();
  const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
  await panel.getByRole('button',{name:new RegExp(source.name)}).click();
  return {workspace,org,source,target,task,agent,lease,execution,panel};
}

test('an active execution requests a vacant responsibility, and the actual reply stays readable across reloads and succession',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-request-browser-'));
  try {
    const {workspace,org,source,target,task,lease,execution,panel}=await setup(page,root);
    await expect(panel.getByText('Cross-role requests and actual replies',{exact:true})).toBeVisible();
    await panel.getByText('Cross-role requests and actual replies',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'Cross-role specialist request'});
    await requests.getByLabel('Request target responsibility').selectOption(target.id);
    await requests.getByLabel('Explicitly shared request content').fill('Share only this: check current specialist evidence');
    const sent=page.waitForResponse(response=>response.url().endsWith(`/executions/${execution.id}/requests`));
    await requests.getByRole('button',{name:'Save specialist request without starting a model',exact:true}).click();
    const created=await (await sent).json();
    expect(created.status).toBe('requested');
    const targetTask=(await read(page,`/roles/${target.id}/tasks`)).tasks.find((item:{id:string})=>item.id===created.target_task_id);
    expect(targetTask).toBeDefined();
    expect(targetTask.slice_id).not.toBe(task.slice_id);
    expect(JSON.stringify(targetTask)).not.toContain('not to copy');
    expect(JSON.stringify(targetTask)).not.toContain(task.goal);
    expect((await read(page,`/roles/${source.id}/tasks`)).tasks.find((item:{id:string})=>item.id===task.id).owner_role_id).toBe(source.id);
    expect((await read(page,`/tasks/${task.id}/runs`)).runs).toEqual([]);
    await requests.getByText(`View request ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText('No actual reply yet');

    const specialist=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const targetLease=await post(page,`/agents/${specialist.id}/appointments`,{role_id:target.id,ttl:300});
    const first=await post(page,`/appointments/${targetLease.id}/claim`,{token:targetLease.token,task_id:created.target_task_id},200);
    await post(page,`/executions/${first.id}/finish`,{token:targetLease.token,status:'blocked'},200);
    await requests.getByRole('button',{name:'Read latest replies to this request',exact:true}).click();
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText('No actual reply yet; target task status:blocked');
    await post(page,`/organization-tasks/${targetTask.id}/requeue`,{reason:'Continue checking and reply explicitly'},200);
    const targetExecution=await post(page,`/appointments/${targetLease.id}/claim`,{token:targetLease.token,task_id:targetTask.id},200);
    const reply=await post(page,`/executions/${targetExecution.id}/reply`,{token:targetLease.token,message_id:created.message_id,content:'Persisted specialist reply: based on the local check record supplied by the test, the evidence is still insufficient.'});
    await requests.getByRole('button',{name:'Read latest replies to this request',exact:true}).click();
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(reply.content);
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(reply.id);
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(specialist.id);
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(`responsibility at send time:${target.id}`);
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(`Execution:${targetExecution.id}`);
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(`assignment:${targetLease.id}`);

    await connect(page,workspace.id);
    await panel.getByRole('button',{name:new RegExp(source.name)}).click();
    await expect(panel.getByText('Cross-role requests and actual replies',{exact:true})).toBeVisible();
    await panel.getByText('Cross-role requests and actual replies',{exact:true}).click();
    await requests.getByText(`View request ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(reply.content);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);

    await post(page,`/appointments/${lease.id}/revoke`,{},200);
    await panel.getByRole('button',{name:'Refresh organization status',exact:true}).click();
    await expect(panel.getByRole('region',{name:'Cross-role specialist request'})).toHaveCount(0);
    const revoked=await page.request.post(`/api/executions/${execution.id}/requests/result`,{headers,data:{token:lease.token,request_id:created.request_id}});
    expect(revoked.status()).toBe(403);
    const successor=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const newLease=await post(page,`/agents/${successor.id}/appointments`,{role_id:source.id,ttl:300});
    await post(page,`/appointments/${newLease.id}/claim`,{token:newLease.token,task_id:task.id},200);
    await panel.getByRole('button',{name:'Refresh organization status',exact:true}).click();
    await expect(panel.getByText('Cross-role requests and actual replies',{exact:true})).toBeVisible();
    await panel.getByText('Cross-role requests and actual replies',{exact:true}).click();
    await requests.getByText(`View request ${created.request_id}`,{exact:true}).click();
    await expect(requests.getByRole('region',{name:'Specialist request result'})).toContainText(reply.content);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);
    expect((await read(page,`/tasks/${targetTask.id}/runs`)).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('specialist replies show the responsibility at send time and do not change when the sending Agent switches later',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-message-identity-'));
  try {
    const {workspace,org,target,execution,lease,panel}=await setup(page,root);
    const created=await post(page,`/executions/${execution.id}/requests`,{
      token:lease.token,request_id:'historical-sender',target_role_id:target.id,
      content:'Verify this sourced specialist opinion',mode:'assistance',
    });
    const specialist=await post(page,`/organizations/${org.id}/agents`,{workspace_id:workspace.id,runtime:'manual'});
    const appointment=await post(page,`/agents/${specialist.id}/appointments`,{role_id:target.id,ttl:300});
    const senderExecution=await post(page,`/appointments/${appointment.id}/claim`,{
      token:appointment.token,task_id:created.target_task_id,
    },200);
    await post(page,`/executions/${senderExecution.id}/reply`,{
      token:appointment.token,message_id:created.message_id,content:'This reply belongs to the original specialist responsibility',
    });
    const later=await post(page,`/organizations/${org.id}/roles`,{name:'Sender later responsibility'});
    await post(page,`/agents/${specialist.id}/switch`,{role_id:later.id,ttl:300},200);
    await panel.getByText('Cross-role requests and actual replies',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'Cross-role specialist request'});
    await requests.getByText(`View request ${created.request_id}`,{exact:true}).click();
    const result=requests.getByRole('region',{name:'Specialist request result'});
    await expect(result).toContainText(`responsibility at send time:${target.id}`);
    await expect(result).toContainText(`Execution:${senderExecution.id}`);
    await expect(result).toContainText(`assignment:${appointment.id}`);
    await expect(result).not.toContainText(`responsibility at send time:${later.id}`);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('when submitted but the response is lost, retry with the same request ID without creating a duplicate target task',async({page})=>{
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
    await expect(panel.getByText('Cross-role requests and actual replies',{exact:true})).toBeVisible();
    await panel.getByText('Cross-role requests and actual replies',{exact:true}).click();
    const requests=panel.getByRole('region',{name:'Cross-role specialist request'});
    await requests.getByLabel('Request target responsibility').selectOption(target.id);
    await requests.getByLabel('Specialist request mode').selectOption('collaboration');
    await requests.getByLabel('Explicitly shared request content').fill('Clarify collaboration scope without starting native execution');
    await requests.getByRole('button',{name:'Save specialist request without starting a model',exact:true}).click();
    await expect(requests.getByRole('alert')).toBeVisible();
    await expect(requests.getByLabel('Explicitly shared request content')).toBeDisabled();
    await requests.getByRole('button',{name:'Retry the same specialist request',exact:true}).click();
    await expect(requests.getByRole('alert')).toHaveCount(0);
    expect(payloads).toHaveLength(2);
    expect(payloads[0]).toEqual(payloads[1]);
    expect((await read(page,`/roles/${target.id}/tasks`)).tasks).toHaveLength(1);
    const saved=await read(page,`/events?workspace_id=${task.workspace_id}&task_id=${task.id}&limit=1000`);
    expect(saved.events.filter((event:{kind:string})=>event.kind==='organization.requested')).toHaveLength(1);
    expect((await read(page,`/tasks/${task.id}/runs`)).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
