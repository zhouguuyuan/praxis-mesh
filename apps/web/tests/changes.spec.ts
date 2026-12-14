// Real temporary repository → authenticated HTTP → read-only workbench; no model calls and no changes to user repositories.
import {test,expect} from '@playwright/test';
import {mkdtemp,mkdir,writeFile,readFile,rm} from 'node:fs/promises';
import {execFileSync} from 'node:child_process';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

test('working-file differences from HEAD, untracked and binary files, with Git state preserved',async({page},testInfo)=>{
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
    await page.getByRole('button',{name:'Settings',exact:true}).click();
    await page.getByLabel(/local platform access token/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'Apply connection to this page',exact:true}).click();
    await expect(page.getByText('Local platform connected',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    await page.getByRole('button',{name:'Refresh data',exact:true}).click();
    await page.getByLabel('Select workspace').selectOption(workspace.id);
    await page.getByRole('button',{name:'Code changes',exact:true}).click();
    const panel=page.getByRole('region',{name:'Read-only code changes'});
    await panel.getByRole('button',{name:/^tracked\.txt/}).click();
    const preview=panel.getByLabel('File diff text');
    await expect(preview).toContainText('working change');
    await expect(preview).toContainText('base line');
    await expect(preview).not.toContainText('staged change');
    await expect(panel.getByText(/Current working files relative to HEAD \(including staged changes\)/)).toBeVisible();
    await expect(panel.getByText('Lists only tracked files; untracked files and directories are not enumerated, so this does not mean the whole workspace is clean.',{exact:true})).toBeVisible();
    await expect(panel.getByRole('button',{name:/^untracked\.txt/})).toHaveCount(0);
    await expect(panel).not.toContainText('untracked private body');
    await panel.getByRole('button',{name:/^binary\.dat/}).click();
    await expect(panel.getByText('Binary file; no text diff available.',{exact:true})).toBeVisible();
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
