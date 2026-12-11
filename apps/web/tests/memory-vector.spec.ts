// 真实浏览器→认证 API→Qdrant 本地持久索引；合成二维编码，不调用模型。
import {test,expect} from '@playwright/test';
import {mkdtemp,rm} from 'node:fs/promises';
import {tmpdir} from 'node:os';
import {join} from 'node:path';

test('显式建立单条索引后可跨语言召回，更新后需重新建立索引',async({page},testInfo)=>{
  test.skip(process.env.PRAXISMESH_TEST_CONTEXT_INDEX!=='1','需显式启动独立 Qdrant 浏览器夹具，不自动安装或加载模型');
  const root=await mkdtemp(join(tmpdir(),'praxismesh-vector-browser-'));
  const headers={Authorization:'Bearer browser-integration-test-only'};
  try{
    await page.goto('/');
    await page.getByRole('button',{name:'设置',exact:true}).click();
    await page.getByLabel(/本机平台访问令牌/).fill('browser-integration-test-only');
    await page.getByRole('button',{name:'应用当前页面连接',exact:true}).click();
    await expect(page.getByText('本机平台已连接',{exact:true})).toBeVisible();
    const attached=await page.request.post('/api/workspaces',{headers,data:{path:root,kind:'persistent'}});
    expect(attached.status()).toBe(201);
    const workspace=await attached.json();
    const response=await page.request.post(`/api/workspaces/${workspace.id}/memory`,{headers,data:{content:'Keep access tokens out of version control.',source:'fixture:browser-vector'}});
    expect(response.status()).toBe(201);
    const record=await response.json();
    await page.getByRole('button',{name:'刷新数据',exact:true}).click();
    await page.getByLabel('选择工作空间').selectOption(workspace.id);
    await page.getByRole('button',{name:'记忆',exact:true}).click();
    const panel=page.getByRole('region',{name:'工作空间记忆管理'});
    const search=async(query:string)=>{
      await panel.getByLabel('记忆检索词').fill(query);
      await panel.getByRole('button',{name:'检索',exact:true}).click();
    };
    await search('tokens');
    const item=panel.getByRole('article',{name:`记忆记录 ${record.id}`});
    await expect(item).toBeVisible();
    await expect(panel.getByText(/本地语义检索可用/)).toBeVisible();
    await item.getByRole('button',{name:'建立语义索引',exact:true}).click();
    await expect(panel.getByRole('status')).toContainText('已为选中的记忆建立本地语义索引');
    await search('如何管理访问密钥');
    await expect(item).toContainText('Keep access tokens');
    // 非词面检索真实命中，结果仍为参考数据。
    await expect(item).toContainText('仅作参考数据');
    const changed=await page.request.patch(`/api/workspaces/${workspace.id}/memory/${record.id}`,{headers,data:{content:'Updated access token policy.'}});
    expect(changed.status()).toBe(200);
    await expect(item).toHaveCount(0); // SSE 刷新后，旧向量版本被排除。
    await search('Updated');
    await expect(item).toBeVisible();
    const indexed=page.waitForResponse(response=>new URL(response.url()).pathname.endsWith('/memory/index'));
    await item.getByRole('button',{name:'建立语义索引',exact:true}).click();
    expect((await indexed).status()).toBe(200);
    await search('新的密钥管理规则');
    await expect(item).toContainText('Updated access token policy.');
    await page.setViewportSize({width:390,height:844});
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    await page.screenshot({path:testInfo.outputPath('memory-vector-phone.png'),fullPage:true});
  }finally{
    await rm(root,{recursive:true,force:true});
  }
});
