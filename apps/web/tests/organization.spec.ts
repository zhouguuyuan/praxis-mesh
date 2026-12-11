// 真实浏览器→组织API→临时SQLite→合成原生子进程；不调用模型、不修改生产状态。
import { test, expect } from '@playwright/test';
import { mkdtemp, readFile, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

test('职责、任职、直接人机输入、实际执行与空缺收件箱完整闭环',async({page},testInfo)=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  page.on('console',message=>{if(message.type()==='error'&&message.text().includes('same key'))errors.push(message.text());});
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'组织与任职',exact:true});
    await panel.getByLabel('新组织名称').fill('浏览器验收组织');
    await panel.getByRole('button',{name:'建立组织',exact:true}).click();
    await expect(panel.getByLabel('选择组织')).toContainText('浏览器验收组织');
    await panel.getByText('添加角色',{exact:true}).click();
    await panel.getByLabel('角色名称',{exact:true}).fill('交付职责');
    await panel.getByLabel('职责与交付范围').fill('完成临时验收工作，保留长期知识');
    await panel.getByRole('button',{name:'添加单人职责',exact:true}).click();
    await expect(panel.getByRole('region',{name:'角色详情'})).toBeVisible();
    await panel.getByText('注册顶层 Agent',{exact:true}).click();
    await panel.getByLabel('Runtime 标识',{exact:true}).fill('organization-browser-fixture');
    await panel.getByRole('button',{name:'在当前工作空间登记',exact:true}).click();
    await expect(panel.getByLabel('选择任职 Agent')).not.toHaveValue('');
    await panel.getByRole('button',{name:'获取 60 秒任职',exact:true}).click();
    await expect(panel.getByText(/任职代次/)).toBeVisible();
    await panel.getByText('添加有来源的角色知识',{exact:true}).click();
    await panel.getByLabel('知识内容',{exact:true}).fill('deployment');
    await panel.getByLabel('来源',{exact:true}).fill('本地验收知识');
    await panel.getByRole('button',{name:'保存角色知识',exact:true}).click();
    await expect(panel.getByText('来源：本地验收知识',{exact:true})).toBeVisible();
    await panel.getByLabel('人类输入意图').selectOption('task');
    await panel.getByLabel('原始内容',{exact:true}).fill('写出合成测试成果并保留任务检查点');
    await panel.getByRole('button',{name:'保存并交给此职责',exact:true}).click();
    const taskPanel=panel.getByRole('region',{name:'角色任务队列'});
    const claimedResponse=page.waitForResponse(response=>/\/appointments\/[^/]+\/claim$/.test(response.url())&&response.request().method()==='POST');
    await taskPanel.getByRole('button',{name:'以当前任职认领',exact:true}).click();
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
    await taskPanel.getByLabel('确认调用此 Agent 的 Runtime，保留原生审批，可能消耗额度').check();
    await taskPanel.getByRole('button',{name:'启动当前执行',exact:true}).click();
    await expect(taskPanel.getByText(/Runtime 清理：confirmed/)).toBeVisible({timeout:15000});
    expect(await readFile(join(root,'organization-result.txt'),'utf8')).toBe('actual browser fixture artifact');
    await taskPanel.getByLabel('人类确认目标已交付',{exact:true}).fill('真实读取临时成果内容正确，原生收据和检查点已保存');
    await taskPanel.getByRole('button',{name:'保存证据并完成任务',exact:true}).click();
    await expect(taskPanel.getByText('完成',{exact:true})).toBeVisible();
    // 接收Agent与专业目标Role分别记录；知识回答不要求用户换原生会话。
    await panel.getByLabel('人类输入意图').selectOption('question');
    await panel.getByLabel('原始内容',{exact:true}).fill('deployment');
    await panel.getByRole('button',{name:'保存并交给此职责',exact:true}).click();
    await expect(panel.getByRole('status')).toContainText('本地验收知识');
    const inputs=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(inputs.directives.some((item:{intent:string;received_by:string|null})=>item.intent==='question'&&!!item.received_by)).toBe(true);
    // 公共事实通过同一Agent/Role入口回答，不误建专业协助任务。
    for(const [scope,owner,marker] of [
      ['organization',org.id,'PublicOrganizationBrowserFact'],
      ['workspace',workspace.id,'PublicWorkspaceBrowserFact'],
    ]){
      const source=`实际公共知识来源-${scope}`;
      const memory=await page.request.post(`/api/organizations/${org.id}/memories`,{
        headers,data:{scope,owner_id:owner,content:marker,source},
      });
      expect(memory.status()).toBe(201);
      await panel.getByLabel('原始内容',{exact:true}).fill(marker);
      await panel.getByRole('button',{name:'保存并交给此职责',exact:true}).click();
      await expect(panel.getByRole('status')).toContainText(source);
    }
    const publicAnswers=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(publicAnswers.tasks.length).toBe(inputs.tasks.length);
    await panel.getByLabel('人类输入意图').selectOption('');
    await panel.getByLabel('原始内容',{exact:true}).fill('  尚未明确职责的原始输入\n');
    const unresolvedResponse=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'保存原文并按意图路由',exact:true}).click();
    const unresolved=await unresolvedResponse;
    expect(unresolved.request().postDataJSON().role_id).toBeNull();
    const saved=await unresolved.json();
    expect(saved.content).toBe('  尚未明确职责的原始输入\n');
    expect(saved.status).toBe('unresolved');
    await panel.getByRole('button',{name:'撤销任职并中断所属执行',exact:true}).click();
    await expect(panel.getByText('当前空缺。队列、指令和记忆不会随 Agent 退出消失。',{exact:true})).toBeVisible();
    await panel.getByText('发送角色消息',{exact:true}).click();
    await panel.getByLabel('消息内容',{exact:true}).fill('空缺职责仍应保留这条请求');
    await panel.getByRole('button',{name:'保存角色消息',exact:true}).click();
    await expect(panel.getByRole('region',{name:'角色收件箱'})).toContainText('空缺职责仍应保留这条请求');
    await page.reload();
    // 令牌只在页面内存；重载后重新授权，不存浏览器持久状态。
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await expect(panel.getByRole('region',{name:'角色收件箱'})).toContainText('空缺职责仍应保留这条请求');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    const semanticCheckbox=panel.getByLabel(/明确授权本次语义解析/);
    expect((await semanticCheckbox.boundingBox())!.width).toBeLessThan(25);
    await panel.scrollIntoViewIfNeeded();
    await page.screenshot({path:testInfo.outputPath('organization-phone.png'),fullPage:true});
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('专业协助回复从真实消息返回原输入且重载后可读',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-question-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'专业回复验收',workspace_id:workspace.id}})).json();
    const role=await (await page.request.post(`/api/organizations/${org.id}/roles`,{headers,data:{name:'专业职责',purpose:'回答实际专业问题'}})).json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'组织与任职',exact:true});
    await panel.getByLabel('人类输入意图').selectOption('question');
    await panel.getByLabel('原始内容',{exact:true}).fill('需要专业判断的原始问题');
    const sent=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await panel.getByRole('button',{name:'保存并交给此职责',exact:true}).click();
    const response=await sent;
    expect(response.status()).toBe(201);
    const input=await response.json();
    expect(input.response.status).toBe('assistance_requested');
    const receipt=panel.getByRole('status');
    await expect(receipt).toContainText('assistance_requested');
    const agent=await (await page.request.post(`/api/organizations/${org.id}/agents`,{headers,data:{workspace_id:workspace.id,runtime:'organization-browser-fixture'}})).json();
    const appointment=await (await page.request.post(`/api/agents/${agent.id}/appointments`,{headers,data:{role_id:role.id}})).json();
    const execution=await (await page.request.post(`/api/appointments/${appointment.id}/claim`,{headers,data:{token:appointment.token,task_id:input.response.task_id}})).json();
    const reply=await page.request.post(`/api/executions/${execution.id}/reply`,{headers,data:{token:appointment.token,message_id:input.response.message_id,content:'实测专业回复：依据实际检查记录。'}});
    expect(reply.status()).toBe(201);
    const message=await reply.json();
    await receipt.getByRole('button',{name:'刷新此输入回复',exact:true}).click();
    await expect(receipt).toContainText('实测专业回复：依据实际检查记录。');
    await expect(receipt).toContainText(message.id);
    await expect(receipt).toContainText('data_only');
    await page.reload();
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const history=page.getByRole('region',{name:'角色历史指令'});
    await history.getByText('专业回复与来源',{exact:true}).click();
    await expect(history).toContainText('实测专业回复：依据实际检查记录。');
    expect((await (await page.request.get(`/api/tasks/${input.response.task_id}/runs`,{headers})).json()).runs).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});

test('角色收件箱按真实任务片读取、发送与回复，切换职责不沿用私有消息',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-inbox-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  async function post(path:string,data:unknown) {
    const response=await page.request.post(`/api${path}`,{headers,data});
    expect(response.status(),await response.text()).toBe(201);
    return response.json();
  }
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const workspace=await post('/workspaces',{path:root,kind:'persistent'});
    const org=await post('/organizations',{name:'任务片收件箱',workspace_id:workspace.id});
    const role=await post(`/organizations/${org.id}/roles`,{name:'交付职责',purpose:'任务隔离'});
    const other=await post(`/organizations/${org.id}/roles`,{name:'其他职责',purpose:'不继承消息'});
    const task=await post(`/roles/${role.id}/tasks`,{workspace_id:workspace.id,goal:'当前任务',acceptance:['交付']});
    const sibling=await post(`/roles/${role.id}/tasks`,{workspace_id:workspace.id,goal:'另一任务',acceptance:['交付']});
    const publicMessage=await post(`/organizations/${org.id}/messages`,{role_id:role.id,content:'职责公共通知'});
    const privateMessage=await post(`/organizations/${org.id}/messages`,{role_id:role.id,task_id:task.id,content:'当前任务私有资料'});
    await post(`/organizations/${org.id}/messages`,{role_id:role.id,task_id:sibling.id,content:'另一任务私有资料'});
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'组织与任职',exact:true});
    await panel.getByRole('button',{name:/交付职责/}).click();
    const inbox=panel.getByRole('region',{name:'角色收件箱'});
    await expect(inbox).toContainText('职责公共通知');
    await expect(inbox).not.toContainText('当前任务私有资料');
    await inbox.getByLabel('收件箱范围').selectOption(task.id);
    await expect(inbox).toContainText('当前任务私有资料');
    await expect(inbox).not.toContainText('另一任务私有资料');
    await inbox.getByText('发送角色消息',{exact:true}).click();
    await inbox.getByLabel('消息内容',{exact:true}).fill('只给当前任务的后续信息');
    const sent=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'保存角色消息',exact:true}).click();
    const saved=await (await sent).json();
    expect(saved.task_id).toBe(task.id);
    expect(saved.slice_id).toBe(task.slice_id);
    await inbox.getByLabel('消息类型').selectOption('reply');
    await inbox.getByLabel('回复的原消息').selectOption(privateMessage.id);
    await inbox.getByLabel('消息内容',{exact:true}).fill('私有资料的实际回复');
    const replied=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'保存角色消息',exact:true}).click();
    const reply=await (await replied).json();
    expect(reply.reply_to).toBe(privateMessage.id);
    expect(reply.slice_id).toBe(task.slice_id);
    // 任务视图也可回复公共通知，但不能将其静默转换成私有回复。
    await inbox.getByLabel('回复的原消息').selectOption(publicMessage.id);
    await inbox.getByLabel('消息内容',{exact:true}).fill('公共通知的实际回复');
    const publicReply=page.waitForResponse(response=>response.url().endsWith('/messages')&&response.request().method()==='POST');
    await inbox.getByRole('button',{name:'保存角色消息',exact:true}).click();
    const publicSaved=await (await publicReply).json();
    expect(publicSaved.slice_id).toBeNull();
    expect(publicSaved.task_id).toBeNull();
    await panel.getByRole('button',{name:new RegExp(other.name)}).click();
    await expect(inbox.getByLabel('收件箱范围')).toHaveValue('');
    await expect(inbox).not.toContainText('当前任务私有资料');
    await panel.getByRole('button',{name:/交付职责/}).click();
    await expect(inbox.getByLabel('收件箱范围')).toHaveValue('');
    await expect(inbox).toContainText('公共通知的实际回复');
    await expect(inbox).not.toContainText('私有资料的实际回复');
  } finally {await rm(root,{recursive:true,force:true});}
});

test('职责建议显式确认与原有任务入口接入同一组织核心',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-canonical-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'职责建议组织',workspace_id:workspace.id}})).json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'组织与任职',exact:true});
    await panel.getByText('从项目价值流预览职责建议',{exact:true}).click();
    await panel.getByRole('button',{name:'预览当前项目的角色建议',exact:true}).click();
    await expect(panel.getByText('缺少可验证语义区划，仅提供待确认的通用职责候选。',{exact:true})).toBeVisible();
    const apply=panel.getByRole('button',{name:'确认建立建议角色',exact:true});
    await expect(apply).toBeDisabled();
    await panel.getByLabel('我已核对这些职责建议，明确建立上述角色；不把模型推断视为事实').check();
    await apply.click();
    await expect(panel.getByText('已按确认的职责建议建立角色，未自动授予任职或执行任务。',{exact:true})).toBeVisible();
    await page.getByRole('button',{name:'新任务',exact:true}).click();
    const dialog=page.getByRole('dialog',{name:'创建任务'});
    await dialog.getByLabel('任务目标').fill('原入口的组织任务');
    await dialog.getByLabel('验收条件（每行一项）').fill('成果文件可读');
    await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
    await expect(dialog).toBeHidden();
    await page.getByLabel('选择 Runtime',{exact:true}).selectOption('organization-browser-fixture');
    await page.getByRole('button',{name:'开始执行',exact:true}).click();
    await expect(page.getByLabel('成果文件可读',{exact:true})).toBeVisible({timeout:15000});
    expect(await readFile(join(root,'organization-result.txt'),'utf8')).toBe('actual browser fixture artifact');
    await page.getByLabel('成果文件可读',{exact:true}).fill('实际读取成果，内容正确；已核对Run结果');
    await page.getByRole('button',{name:'提交验收声明',exact:true}).click();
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

test('一条原始指令明确投递两个职责且第三职责不被广播',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-targets-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  const errors:string[]=[];
  page.on('pageerror',error=>errors.push(error.message));
  try {
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    const workspace=await (await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}})).json();
    const org=await (await page.request.post('/api/organizations',{headers,data:{name:'多职责指令验收',workspace_id:workspace.id}})).json();
    const roles:Record<string,string>={};
    for(const name of ['兼容维护','样本研究','其他职责']){
      const response=await page.request.post(`/api/organizations/${org.id}/roles`,{headers,data:{name}});
      expect(response.status()).toBe(201);
      roles[name]=(await response.json()).id;
    }
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    const panel=page.getByRole('region',{name:'组织与任职',exact:true});
    await panel.getByLabel('人类输入意图').selectOption('directive');
    await panel.getByLabel('指令作用范围').selectOption('explicit_roles');
    const submit=panel.getByRole('button',{name:'保存并投递明确职责',exact:true});
    await expect(submit).toBeDisabled();
    await panel.getByLabel('指令目标 兼容维护',{exact:true}).check();
    await panel.getByLabel('兼容维护 的明确条款',{exact:true}).fill('  保留兼容接口\n');
    await panel.getByLabel('指令目标 样本研究',{exact:true}).check();
    await panel.getByLabel('样本研究 的明确条款',{exact:true}).fill('优先检查数据泄漏');
    await panel.getByLabel('原始内容',{exact:true}).fill('只按两个明确职责条款工作，不影响其他职责');
    const sent=page.waitForResponse(response=>response.url().endsWith('/interact')&&response.request().method()==='POST');
    await submit.click();
    const response=await sent;
    expect(response.status()).toBe(201);
    const input=await response.json();
    expect(input.status).toBe('active');
    expect(input.role_id).toBeNull();
    expect(input.targets.map((target:{role_id:string})=>target.role_id).sort()).toEqual([roles['兼容维护'],roles['样本研究']].sort());
    await expect(panel.getByRole('region',{name:'多职责正式指令',exact:true})).toContainText('保留兼容接口');
    await expect(panel.getByRole('region',{name:'归属待确认输入',exact:true})).toHaveCount(0);
    await panel.getByRole('button',{name:/^其他职责/}).click();
    await expect(panel.getByRole('region',{name:'角色历史指令',exact:true})).not.toContainText(input.id);
    await panel.getByRole('button',{name:/^兼容维护/}).click();
    const scope=panel.getByRole('region',{name:'角色历史指令',exact:true}).getByRole('region',{name:'明确职责范围',exact:true});
    await expect(scope).toContainText('保留兼容接口');
    await expect(scope).not.toContainText('优先检查数据泄漏');
    await page.reload();
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'Agent',exact:true}).click();
    await expect(page.getByRole('region',{name:'多职责正式指令',exact:true})).toContainText(input.id);
    const snapshot=await (await page.request.get(`/api/organizations/${org.id}/snapshot`,{headers})).json();
    expect(snapshot.directives).toHaveLength(1);
    expect(snapshot.tasks).toEqual([]);
    expect(snapshot.agents).toEqual([]);
    expect(new Set(snapshot.messages.map((message:{role_id:string})=>message.role_id))).toEqual(new Set([roles['兼容维护'],roles['样本研究']]));
    expect(errors).toEqual([]);
  } finally {await rm(root,{recursive:true,force:true});}
});
