import { test, expect } from '@playwright/test';
import type { Page } from '@playwright/test';
import { mkdtemp, rm } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';

const source={id:'source-task',workspace_id:'ws-a',slice_id:'old-slice',goal:'修复原任务',status:'failed',created_at:1,
  context:'问题背景\n<script>window.taskDataExecuted=true</script>',constraints:['保留修改\n包括未跟踪文件','不改生产'],acceptance:['回归通过\n附上命令结果'],owner_role_id:'original-role'};

async function fixture(page:Page) {
  const state={posts:[] as Record<string,unknown>[],tasks:[source] as Array<Record<string,unknown>>,fail:false};
  await page.route('**/api/**',async route=>{
    const url=new URL(route.request().url());
    let body:unknown={};
    if(url.pathname==='/api/workspaces')body={workspaces:['a','b'].map(id=>({id:`ws-${id}`,root:`/fixture/${id}`,kind:'persistent',status:'active',touched_at:1}))};
    else if(url.pathname==='/api/tasks') {
      if(route.request().method()==='POST') {
        const input=route.request().postDataJSON();state.posts.push(input);
        if(state.fail)return route.fulfill({status:422,json:{detail:'合成失败：请检查任务定义'}});
        const created={...input,id:`task-new-${state.posts.length}`,slice_id:'new-slice',status:'ready',created_at:2};
        state.tasks.push(created);return route.fulfill({status:201,json:created});
      }
      body={tasks:state.tasks.filter(task=>task.workspace_id===url.searchParams.get('workspace_id'))};
    } else if(url.pathname==='/api/runtimes')body={runtimes:[]};
    else if(url.pathname.endsWith('/runs')) {
      expect(route.request().method()).toBe('GET');
      body={runs:url.pathname.includes('source-task')?[{id:'old-run',runtime:'fixture',status:'failed',session_id:'must-not-copy',result:{receipt:{old:true}}}]:[]};
    } else if(url.pathname==='/api/events')body={events:[]};
    else if(url.pathname.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:body});
  });
  await page.goto('/?page=tasks&workspace=ws-a&task=source-task');
  await expect(page.locator('.run-panel')).toContainText(source.goal);
  return state;
}

async function openNew(page:Page) {
  await page.getByRole('button',{name:'新任务',exact:true}).click();
  return page.getByRole('dialog',{name:'创建任务',exact:true});
}

test('定义安全展示，复用多行条目保持原样且只创建独立任务',async({page})=>{
  const state=await fixture(page);
  const definition=page.getByRole('region',{name:'任务定义',exact:true});
  await definition.getByText('查看背景、约束和验收条件',{exact:true}).click();
  await expect(definition).toContainText(source.context);
  expect(await page.evaluate(()=>Object.hasOwn(window,'taskDataExecuted'))).toBe(false);
  await definition.getByRole('button',{name:'用作新任务草稿'}).click();
  const dialog=page.getByRole('dialog',{name:'创建任务',exact:true});
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue(source.goal);
  await expect(dialog.getByLabel('背景资料（可选）')).toHaveValue(source.context);
  await expect(dialog).toContainText('不复制角色、依赖、Session');
  await expect(dialog).toContainText('未编辑的列表保持原样');
  expect(state.posts).toHaveLength(0);
  await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts).toEqual([{workspace_id:'ws-a',goal:source.goal,context:source.context,constraints:source.constraints,acceptance:source.acceptance}]);
  await expect(page).toHaveURL(/task=task-new-1/);
  await expect(page.locator('.run-row')).toHaveCount(0);
  expect(source.status).toBe('failed');
});

test('背景、逐行约束和验收精确提交，失败保留所有输入且手动修正后重试',async({page})=>{
  const state=await fixture(page);state.fail=true;
  const dialog=await openNew(page);
  await dialog.getByLabel('任务目标',{exact:true}).fill('  明确新目标  ');
  await dialog.getByLabel('背景资料（可选）').fill(' 背景原文\n第二行 ');
  await dialog.getByLabel('执行约束（每行一项，可选）').fill(' 保留文件 \n\n 不改权限 ');
  await dialog.getByLabel('验收条件（每行一项）').fill(' 实际回归通过 \n\n 手工检查 ');
  await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
  await expect(dialog.getByRole('alert')).toContainText('合成失败');
  await expect(dialog.getByLabel('背景资料（可选）')).toHaveValue(' 背景原文\n第二行 ');
  expect(state.posts).toHaveLength(1);
  expect(state.posts[0]).toEqual({workspace_id:'ws-a',goal:'明确新目标',context:' 背景原文\n第二行 ',constraints:['保留文件','不改权限'],acceptance:['实际回归通过','手工检查']});
  state.fail=false;
  await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[1]).toEqual(state.posts[0]);
});

test('草稿按工作空间隔离，关闭重开保留但不静默搬到另一项目',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('任务目标',{exact:true}).fill('A 的未提交草稿');
  await dialog.getByLabel('背景资料（可选）').fill('A 的背景');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByLabel('选择工作空间').selectOption('ws-b');
  dialog=await openNew(page);
  await expect(dialog).toContainText('/fixture/b');
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue('');
  await dialog.getByLabel('任务目标',{exact:true}).fill('B 的未提交草稿');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  await page.getByLabel('选择工作空间').selectOption('ws-a');
  dialog=await openNew(page);
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue('A 的未提交草稿');
  await expect(dialog.getByLabel('背景资料（可选）')).toHaveValue('A 的背景');
});

test('覆盖未提交草稿需要确认，取消不丢原输入',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('任务目标',{exact:true}).fill('不能丢失的草稿');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  page.once('dialog',prompt=>prompt.dismiss());
  await page.getByRole('button',{name:'用作新任务草稿'}).click();
  await expect(page.getByRole('dialog',{name:'创建任务'})).toHaveCount(0);
  dialog=await openNew(page);
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue('不能丢失的草稿');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  page.once('dialog',prompt=>prompt.accept());
  await page.getByRole('button',{name:'用作新任务草稿'}).click();
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue(source.goal);
});

test('超过100项不提交，编辑复用列表后明确按行解析且手机无溢出',async({page},testInfo)=>{
  const state=await fixture(page);
  await page.getByRole('button',{name:'用作新任务草稿'}).click();
  const dialog=page.getByRole('dialog',{name:'创建任务'});
  await dialog.getByLabel('执行约束（每行一项，可选）').fill(Array.from({length:101},(_,index)=>`约束${index}`).join('\n'));
  await expect(dialog.getByRole('alert')).toContainText('最多 100 项');
  await expect(dialog.getByRole('button',{name:'创建任务',exact:true})).toBeDisabled();
  expect(state.posts).toHaveLength(0);
  await dialog.getByLabel('执行约束（每行一项，可选）').fill('明确新约束\n第二条');
  await dialog.getByLabel('验收条件（每行一项）').fill('明确新验收\n第二项');
  await page.setViewportSize({width:390,height:844});
  expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
  await dialog.screenshot({path:testInfo.outputPath('task-definition-phone.png')});
  await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0].constraints).toEqual(['明确新约束','第二条']);
  expect(state.posts[0].acceptance).toEqual(['明确新验收','第二项']);
});

test('表单绑定打开时工作空间，浏览器后退不改投其他项目',async({page})=>{
  const state=await fixture(page);
  await page.getByLabel('选择工作空间').selectOption('ws-b');
  const dialog=await openNew(page);
  await dialog.getByLabel('任务目标',{exact:true}).fill('归属 B 的任务');
  await dialog.getByLabel('验收条件（每行一项）').fill('检查归属 B');
  await page.goBack();
  await expect(page).toHaveURL(/workspace=ws-a/);
  await expect(dialog).toContainText('/fixture/b');
  await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
  await expect(dialog).toHaveCount(0);
  expect(state.posts[0].workspace_id).toBe('ws-b');
});

test('退出登录清空敏感草稿，不写入浏览器持久存储',async({page})=>{
  await fixture(page);
  let dialog=await openNew(page);
  await dialog.getByLabel('任务目标',{exact:true}).fill('只应留在本页的草稿');
  await dialog.getByLabel('背景资料（可选）').fill('敏感背景标记');
  await dialog.getByRole('button',{name:'关闭',exact:true}).click();
  expect(await page.evaluate(()=>JSON.stringify({...localStorage,...sessionStorage}))).not.toContain('敏感背景标记');
  await page.getByRole('button',{name:'设置',exact:true}).click();
  await page.getByRole('button',{name:'退出本页登录',exact:true}).click();
  await expect(page.getByRole('heading',{name:'继续工作'})).toBeVisible();
  dialog=await openNew(page);
  await expect(dialog.getByLabel('任务目标',{exact:true})).toHaveValue('');
  await expect(dialog.getByLabel('背景资料（可选）')).toHaveValue('');
});

test('真实任务定义从表单持久化并由合成Runtime实际消费，复用不自动执行',async({page})=>{
  const root=await mkdtemp(join(tmpdir(),'praxismesh-task-definition-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try {
    const response=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'temporary'}});
    expect(response.status()).toBe(201);
    const workspace=await response.json();
    const launch=await page.request.post('/api/auth/launch',{headers});
    await page.goto((await launch.json()).path);
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    const dialog=await openNew(page);
    await dialog.getByLabel('任务目标',{exact:true}).fill('检查完整任务定义');
    await dialog.getByLabel('背景资料（可选）').fill('背景证据\n保留 Unicode 中文');
    await dialog.getByLabel('执行约束（每行一项，可选）').fill('不改生产\n保留原文件');
    await dialog.getByLabel('验收条件（每行一项）').fill('检查消费结果\n单独人工验收');
    await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
    await expect(dialog).toHaveCount(0);
    const originalId=new URL(page.url()).searchParams.get('task');
    await page.getByLabel('选择 Runtime').selectOption('browser-definition-fixture');
    await page.getByRole('button',{name:'开始执行',exact:true}).click();
    await expect(page.locator('.run-row .badge')).toContainText('已完成');
    const runs=await (await page.request.get(`/api/tasks/${originalId}/runs`,{headers})).json();
    const chunk=await (await page.request.get(`/api/tasks/${originalId}/runs/${runs.runs[0].id}/logs`,{headers})).json();
    const native=JSON.parse(Buffer.from(chunk.data,'base64').toString('utf8'));
    const received=JSON.parse(native.result).received_task;
    expect(received.goal).toBe('检查完整任务定义');
    expect(received.context).toBe('背景证据\n保留 Unicode 中文');
    expect(received.constraints).toEqual(['不改生产','保留原文件']);
    expect(received.acceptance).toEqual(['检查消费结果','单独人工验收']);
    await page.getByRole('button',{name:'用作新任务草稿'}).click();
    await dialog.getByLabel('任务目标',{exact:true}).fill('复用后的新目标');
    await dialog.getByRole('button',{name:'创建任务',exact:true}).click();
    await expect(dialog).toHaveCount(0);
    const newId=new URL(page.url()).searchParams.get('task');
    expect(newId).not.toBe(originalId);
    expect((await (await page.request.get(`/api/tasks/${newId}/runs`,{headers})).json()).runs).toEqual([]);
    const tasks=(await (await page.request.get(`/api/tasks?workspace_id=${workspace.id}`,{headers})).json()).tasks;
    expect(tasks.find((task:{id:string})=>task.id===originalId).status).toBe('awaiting_acceptance');
    expect(tasks.find((task:{id:string})=>task.id===newId).context).toBe(received.context);
  } finally {await rm(root,{recursive:true,force:true});}
});
