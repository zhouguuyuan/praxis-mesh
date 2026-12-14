// Real browser → organization API → temporary SQLite → synthetic native subprocess; no models are called and production state is not modified.
import { test, expect } from '@playwright/test';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('full loop of responsibilities, assignments, direct human input, actual execution and vacant inboxes',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error'&&message.text().includes('same key'))errors.push(message.text());});
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
    await panel.getByLabel('New organization name').fill('Browser acceptance organization');
    await panel.getByRole('button',{name:'Create organization',exact:true}).click();
    await expect(panel.getByLabel('Select organization')).toContainText('Browser acceptance organization');
    await panel.getByText('Add role',{exact:true}).click();
    await panel.getByLabel('Role name',{exact:true}).fill('Delivery responsibility');
    await panel.getByLabel('Responsibilities and deliverables').fill('Complete temporary acceptance work while retaining long-term knowledge');
    await panel.getByRole('button',{name:'Add single-holder responsibility',exact:true}).click();
    await expect(panel.getByRole('region',{name:'Role details'})).toBeVisible();
    await panel.getByText('Register top-level Agent',{exact:true}).click();
    await panel.getByLabel('Runtime ID',{exact:true}).fill('organization-browser-fixture');
    await panel.getByRole('button',{name:'Register in current workspace',exact:true}).click();
    await expect(panel.getByLabel('Select assigned Agent')).not.toHaveValue('');
    await panel.getByRole('button',{name:'Acquire 60-second assignment',exact:true}).click();
    await expect(panel.getByText(/Assignment generation/)).toBeVisible();
    await panel.getByText('Add sourced role knowledge',{exact:true}).click();
    await panel.getByLabel('Knowledge content',{exact:true}).fill('deployment');
    await panel.getByLabel('Source',{exact:true}).fill('Local acceptance knowledge');
    await panel.getByRole('button',{name:'Save role knowledge',exact:true}).click();
    await expect(panel.getByText('Source:Local acceptance knowledge',{exact:true})).toBeVisible();
    await panel.getByLabel('Human input intent').selectOption('task');
    await panel.getByLabel('Original content',{exact:true}).fill('Write synthetic test deliverable and retain task checkpoint');
    await panel.getByRole('button',{name:'Save and send to this responsibility',exact:true}).click();
    const taskPanel=panel.getByRole('region',{name:'Role task queue'});
    const claimedResponse=page.waitForResponse(response=>/\/appointments\/[^/]+\/claim$/.test(response.url())&&response.request().method()==='POST');
    await taskPanel.getByRole('button',{name:'Claim with current assignment',exact:true}).click();
    expect((await claimedResponse).status()).toBe(200);
    const orgs=await (await page.request.get(`/api/organizations?workspace_id=${workspace.id}`,{headers})).json();
    const org=orgs.organizations[0];
    const snapshot=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    const task=snapshot.tasks[0];
    const appointment=snapshot.appointments.find((item:{status:string})=>item.status==='active');
    const executions=await (await page.request.get(`/api/tasks/${task.id}/executions`,{headers})).json();
    const execution=executions.executions[0];
    const checkpoint=await page.request.post(`/api/executions/${execution.id}/checkpoint`,{headers,data:{token:appointment.token,data:{artifact:'organization-result.txt',completed:['selection']}}});
    expect(checkpoint.status()).toBe(200);
    await taskPanel.getByLabel('I confirm calling this Agent’s Runtime, keeping native approvals; this may use quota').check();
    await taskPanel.getByRole('button',{name:'Start current execution',exact:true}).click();
    await expect(taskPanel.getByText(/Runtime cleanup:confirmed/)).toBeVisible({timeout:15000});
    expect(await readFile(join(root,'organization-result.txt'),'utf8')).toBe('actual browser fixture artifact');
    await taskPanel.getByLabel('Human confirms goal delivered',{exact:true}).fill('the temporary deliverable reads back correctly, and the native receipt and checkpoint are saved');
    await taskPanel.getByRole('button',{name:'Save evidence and complete task',exact:true}).click();
    await expect(taskPanel.getByText('Done',{exact:true})).toBeVisible();
    // receiving Agent and specialist target Role are recorded separately; knowledge answers do not require the user to switch native sessions.
    await panel.getByLabel('Human input intent').selectOption('question');
    await panel.getByLabel('Original content',{exact:true}).fill('deployment');
    await panel.getByRole('button',{name:'Save and send to this responsibility',exact:true}).click();
    await expect(panel.getByRole('status')).toContainText('Local acceptance knowledge');
    const inputs=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(inputs.directives.some((item:{intent:string;received_by:string|null})=>item.intent==='question'&&!!item.received_by)).toBe(true);
    // public facts are answered through the same Agent/Role entry without wrongly creating a specialist assistance task.
    for(const [scope,owner,marker] of [
      ['organization',org.id,'PublicOrganizationBrowserFact'],
      ['workspace',workspace.id,'PublicWorkspaceBrowserFact'],
    ]){
      const source=`Actual public knowledge source-${scope}`;
      const memory=await page.request.post(`/api/organizations/${org.id}/memories`,{
        headers,data:{scope,owner_id:owner,content:marker,source},
      });
      expect(memory.status()).toBe(201);
      await panel.getByLabel('Original content',{exact:true}).fill(marker);
      await panel.getByRole('button',{name:'Save and send to this responsibility',exact:true}).click();
      await expect(panel.getByRole('status')).toContainText(source);
    }
    const publicAnswers=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(publicAnswers.tasks.length).toBe(inputs.tasks.length);
    await panel.getByLabel('Human input intent').selectOption('');
    await panel.getByLabel('Original content',{exact:true}).fill('  Original input with unspecified responsibility\n');
    const unresolvedResponse=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'Save original and route by intent',exact:true}).click();
    const unresolved=await unresolvedResponse;
    expect(unresolved.request().postDataJSON().role_id).toBeNull();
    const saved=await unresolved.json();
    expect(saved.content).toBe('  Original input with unspecified responsibility\n');
    expect(saved.status).toBe('unresolved');
    await panel.getByRole('button',{name:'Revoke assignment and interrupt its executions',exact:true}).click();
    await expect(panel.getByText('Currently vacant. Queues, directives and memory do not disappear when an Agent leaves.',{exact:true})).toBeVisible();
    await panel.getByText('Send role message',{exact:true}).click();
    await panel.getByLabel('Message content',{exact:true}).fill('Vacant responsibility must retain this request');
    await panel.getByRole('button',{name:'Save role message',exact:true}).click();
    await expect(panel.getByRole('region',{name:'Role inbox'})).toContainText('Vacant responsibility must retain this request');
    await page.reload();
    // The token lives only in page memory; reauthorize after reload. Nothing is stored in persistent browser state.
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await expect(panel.getByRole('region',{name:'Role inbox'})).toContainText('Vacant responsibility must retain this request');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    const semanticCheckbox=panel.getByLabel(/Explicitly authorize this semantic parse/);
    expect((await semanticCheckbox.boundingBox())!.width).toBeLessThan(25);
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath('organization-phone.png'),fullPage:true});
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('specialist response returns through real messages and remains readable after reload',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-question-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'Specialist response acceptance',workspace_id:workspace.id}})).json();
    const role=await (await page.request.post(`/api/organizations/${org.id}/roles`,{headers,data:{name:'Specialist responsibility',purpose:'Answer actual specialist questions'}})).json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
    await panel.getByLabel('Human input intent').selectOption('question');
    await panel.getByLabel('Original content',{exact:true}).fill('Original question requiring specialist judgment');
    const sent=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'Save and send to this responsibility',exact:true}).click();
    const response=await sent;
    expect(response.status()).toBe(201);
    const input=await response.json();
    expect(input.response.status).toBe('assistance_requested');
    const receipt=panel.getByRole('status');
    await expect(receipt).toContainText('assistance_requested');
    const agent=await (await page.request.post(`/api/organizations/${org.id}/agents`,{headers,data:{workspace_id:workspace.id,runtime:'organization-browser-fixture'}})).json();
    const appointment=await (await page.request.post(`/api/agents/${agent.id}/appointments`,{headers,data:{role_id:role.id}})).json();
    const execution=await (await page.request.post(`/api/appointments/${appointment.id}/claim`,{headers,data:{token:appointment.token,task_id:input.response.task_id}})).json();
    const reply=await page.request.post(`/api/executions/${execution.id}/reply`,{headers,data:{token:appointment.token,message_id:input.response.message_id,content:'Measured specialist reply: based on actual inspection records.'}});
    expect(reply.status()).toBe(201);
    const message=await reply.json();
    await receipt.getByRole('button',{name:'Refresh response to this input',exact:true}).click();
    await expect(receipt).toContainText('Measured specialist reply: based on actual inspection records.');
    await expect(receipt).toContainText(message.id);
    await expect(receipt).toContainText('data_only');
    await page.reload();
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const history=page.getByRole('region',{name:'Role directive history'});
    await history.getByText('Specialist response and sources',{exact:true}).click();
    await expect(history).toContainText('Measured specialist reply: based on actual inspection records.');
    expect((await (await page.request.get(`/api/tasks/${input.response.task_id}/runs`,{headers})).json()).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('role inboxes read, send and reply by real task slice; switching responsibility does not carry over private messages',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-inbox-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  async function post(path:string,data:unknown) {
    const response=await page.request.post(`/api${path}`,{headers,data});
    expect(response.status(),await response.text()).toBe(201);
    return response.json();
  }
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const workspace=await post('/workspaces',{path:root,kind:'persistent'});
    const org=await post('/organizations',{name:'Task-slice inbox',workspace_id:workspace.id});
    const role=await post(`/organizations/${org.id}/roles`,{name:'Delivery responsibility',purpose:'Task isolation'});
    const other=await post(`/organizations/${org.id}/roles`,{name:'Other responsibility',purpose:'Do not inherit messages'});
    const task=await post(`/roles/${role.id}/tasks`,{workspace_id:workspace.id,goal:'Current tasks',acceptance:['Delivery']});
    const sibling=await post(`/roles/${role.id}/tasks`,{workspace_id:workspace.id,goal:'Another task',acceptance:['Delivery']});
    const publicMessage=await post(`/organizations/${org.id}/messages`,{role_id:role.id,content:'Public responsibility notice'});
    const privateMessage=await post(`/organizations/${org.id}/messages`,{role_id:role.id,task_id:task.id,content:'Current task private material'});
    await post(`/organizations/${org.id}/messages`,{role_id:role.id,task_id:sibling.id,content:'Another task private material'});
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
    await panel.getByRole('button',{name:/Delivery responsibility/}).click();
    const inbox=panel.getByRole('region',{name:'Role inbox'});
    await expect(inbox).toContainText('Public responsibility notice');
    await expect(inbox).not.toContainText('Current task private material');
    await inbox.getByLabel('Inbox scope').selectOption(task.id);
    await expect(inbox).toContainText('Current task private material');
    await expect(inbox).not.toContainText('Another task private material');
    await inbox.getByText('Send role message',{exact:true}).click();
    await inbox.getByLabel('Message content',{exact:true}).fill('Follow-up information for current task only');
    const sent=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'Save role message',exact:true}).click();
    const saved=await (await sent).json();
    expect(saved.task_id).toBe(task.id);
    expect(saved.slice_id).toBe(task.slice_id);
    await inbox.getByLabel('Message type').selectOption('reply');
    await inbox.getByLabel('Original message to reply to').selectOption(privateMessage.id);
    await inbox.getByLabel('Message content',{exact:true}).fill('Actual reply to private material');
    const replied=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'Save role message',exact:true}).click();
    const reply=await (await replied).json();
    expect(reply.reply_to).toBe(privateMessage.id);
    expect(reply.slice_id).toBe(task.slice_id);
    // The task view can also reply to public notices but cannot silently turn them into private replies.
    await inbox.getByLabel('Original message to reply to').selectOption(publicMessage.id);
    await inbox.getByLabel('Message content',{exact:true}).fill('Actual reply to public notice');
    const publicReply=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'Save role message',exact:true}).click();
    const publicSaved=await (await publicReply).json();
    expect(publicSaved.slice_id).toBeNull();
    expect(publicSaved.task_id).toBeNull();
    await panel.getByRole('button',{name:new RegExp(other.name)}).click();
    await expect(inbox.getByLabel('Inbox scope')).toHaveValue('');
    await expect(inbox).not.toContainText('Current task private material');
    await panel.getByRole('button',{name:/Delivery responsibility/}).click();
    await expect(inbox.getByLabel('Inbox scope')).toHaveValue('');
    await expect(inbox).toContainText('Actual reply to public notice');
    await expect(inbox).not.toContainText('Actual reply to private material');
  } finally {await rm(root,{recursive:true,force:true});}
});

test('explicit responsibility suggestions and original task entry share the same organization core',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-canonical-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'Responsibility suggestion organization',workspace_id:workspace.id}})).json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
    await panel.getByText('Preview responsibilities from project value streams',{exact:true}).click();
    await panel.getByRole('button',{name:'Preview role suggestions for this project',exact:true}).click();
    await expect(panel.getByText('No verifiable semantic regions; only generic responsibility candidates awaiting confirmation are offered.',{exact:true})).toBeVisible();
    const apply=panel.getByRole('button',{name:'Confirm creation of suggested roles',exact:true});
    await expect(apply).toBeDisabled();
    await panel.getByLabel('I have reviewed these responsibility suggestions and explicitly create the roles above; model inferences are not treated as facts').check();
    await apply.click();
    await expect(panel.getByText('Roles were created from the confirmed responsibility suggestions; no assignments were granted and no tasks were executed automatically.',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'New task',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'Create task'});
    await dialog.getByLabel('Task goal').fill('Organization task from original entry');
    await dialog.getByLabel('Acceptance criteria (one per line)').fill('Deliverable file is readable');
    await dialog.getByRole('button',{name:'Create task',exact:true}).click();
    await expect(dialog).toBeHidden();
    await page.getByLabel('Select Runtime',{exact:true}).selectOption('organization-browser-fixture');
    await page.getByRole('button',{name:'Start execution',exact:true}).click();
    await expect(page.getByLabel('Deliverable file is readable',{exact:true})).toBeVisible({timeout:15000});
    expect(await readFile(join(root,'organization-result.txt'),'utf8')).toBe('actual browser fixture artifact');
    await page.getByLabel('Deliverable file is readable',{exact:true}).fill('Read the actual deliverable; content correct and Run result checked');
    await page.getByRole('button',{name:'Submit acceptance claim',exact:true}).click();
    await expect.poll(async()=>{
      const tasks=await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json();
      return tasks.tasks[0]?.status;
    }).toBe('done');
    const snapshot=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(snapshot.tasks).toHaveLength(1);
    expect(snapshot.agents).toHaveLength(1);
    expect(snapshot.roles).toHaveLength(1);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('one original directive targets two explicit responsibilities without broadcasting to a third',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-targets-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'Multi-role directive acceptance',workspace_id:workspace.id}})).json();
    const roles:Record<string,string>={};
    for(const name of ['Compatibility maintenance','Sample research','Other responsibility']){
      const response=await page.request.post(`/api/organizations/${org.id}/roles`,{headers,data:{name}});
      expect(response.status()).toBe(201);
      roles[name]=(await response.json()).id;
    }
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'Organization and assignments',exact:true});
    await panel.getByLabel('Human input intent').selectOption('directive');
    await panel.getByLabel('Directive scope').selectOption('explicit_roles');
    const submit=panel.getByRole('button',{name:'Save and deliver to explicit responsibilities',exact:true});
    await expect(submit).toBeDisabled();
    await panel.getByLabel('Directive target Compatibility maintenance',{exact:true}).check();
    await panel.getByLabel('Compatibility maintenance explicit clause',{exact:true}).fill('  Preserve compatible interfaces\n');
    await panel.getByLabel('Directive target Sample research',{exact:true}).check();
    await panel.getByLabel('Sample research explicit clause',{exact:true}).fill('Check data leakage first');
    await panel.getByLabel('Original content',{exact:true}).fill('Follow only the two explicit clauses without affecting other responsibilities');
    const sent=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await submit.click();
    const response=await sent;
    expect(response.status()).toBe(201);
    const input=await response.json();
    expect(input.status).toBe('active');
    expect(input.role_id).toBeNull();
    expect(input.targets.map((target:{role_id:string})=>target.role_id).sort()).toEqual([roles['Compatibility maintenance'],roles['Sample research']].sort());
    await expect(panel.getByRole('region',{name:'Multi-role formal directives',exact:true})).toContainText('Preserve compatible interfaces');
    await expect(panel.getByRole('region',{name:'Inputs awaiting ownership confirmation',exact:true})).toHaveCount(0);
    await panel.getByRole('button',{name:/^Other responsibility/}).click();
    await expect(panel.getByRole('region',{name:'Role directive history',exact:true})).not.toContainText(input.id);
    await panel.getByRole('button',{name:/^Compatibility maintenance/}).click();
    const scope=panel.getByRole('region',{name:'Role directive history',exact:true}).getByRole('region',{name:'Explicit responsibility scope',exact:true});
    await expect(scope).toContainText('Preserve compatible interfaces');
    await expect(scope).not.toContainText('Check data leakage first');
    await page.reload();
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await expect(page.getByRole('region',{name:'Multi-role formal directives',exact:true})).toContainText(input.id);
    const snapshot=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(snapshot.directives).toHaveLength(1);
    expect(snapshot.tasks).toEqual([]);
    expect(snapshot.agents).toEqual([]);
    expect(new Set(snapshot.messages.map((message:{role_id:string})=>message.role_id))).toEqual(new Set([roles['Compatibility maintenance'],roles['Sample research']]));
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
