// 真实临时仓库→认证 HTTP→只读工作台，不调用模型或修改用户仓库。
import {test,expect} from '@playwright/test';
import {mkdtemp,mkdir,writeFile,readFile,rm} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

test('当前工作文件相对HEAD差异、未跟踪与二进制，保持Git状态',async({page},testInfo)=>{
  const temporary=await mkdtemp(join(tmpdir(),'praxismesh-changes-browser-'));
  const root=join(temporary,'project');
  const env=Object.fromEntries(Object.entries(process.env).filter(([key])=>!key.startsWith('GIT_')));
  Object.assign(env,{GIT_CONFIG_NOSYSTEM:'1',GIT_CONFIG_GLOBAL:'/dev/null'});
  const git=(...args:string[])=>execFileSync('git',args,{cwd:root,env,encoding:'utf8'}).trim();
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try{
    await mkdir(root);
    git('init','--quiet','--initial-branch=main');
    await writeFile(join(root,'tracked.txt'),'base line\n');
    await writeFile(join(root,'binary.dat'),Buffer.from([0,1,2,3]));
    git('add','--','tracked.txt','binary.dat');
    git('-c','user.name=fixture','-c','user.email=fixture@example.invalid','-c','core.hooksPath=/dev/null','commit','--quiet','--no-gpg-sign','-m','fixture baseline');
    await writeFile(join(root,'tracked.txt'),'staged change\n');
    git('add','--','tracked.txt');
    await writeFile(join(root,'tracked.txt'),'working change\n');
    await writeFile(join(root,'binary.dat'),Buffer.from([0,4,5,6]));
    await writeFile(join(root,'untracked.txt'),'untracked private body must not be previewed');
    const head=git('rev-parse','HEAD');
    const index=await readFile(join(root,'.git','index'));
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'代码变更',exact:true}).click();
    const panel=page.getByRole('region',{name:'只读代码变更'});
    await panel.getByRole('button',{name:/^tracked\.txt/}).click();
    const preview=panel.getByLabel('文件差异文本');
    await expect(preview).toContainText('working change');
    await expect(preview).toContainText('base line');
    await expect(preview).not.toContainText('staged change');
    await expect(panel.getByText(/当前工作文件相对 HEAD（含暂存变更）/)).toBeVisible();
    await expect(panel.getByText('只列出已跟踪文件；未跟踪文件与目录未枚举，不代表整个工作空间干净。',{exact:true})).toBeVisible();
    await expect(panel.getByRole('button',{name:/^untracked\.txt/})).toHaveCount(0);
    await expect(panel).not.toContainText('untracked private body');
    await panel.getByRole('button',{name:/^binary\.dat/}).click();
    await expect(panel.getByText('二进制文件，不提供文本差异。',{exact:true})).toBeVisible();
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('changes-phone.png'),fullPage:false});
    expect(git('rev-parse','HEAD')).toBe(head);
    expect(await readFile(join(root,'.git','index'))).toEqual(index);
    expect(await readFile(join(root,'tracked.txt'),'utf8')).toBe('working change\n');
  }finally{
    await rm(temporary,{recursive:true,force:true});
  }
});
