import {test, expect} from '@playwright/test';

const snapshot = {
  schema:'praxismesh.deployment/1', scenario:'headless', install_method:'wheel',
  data_home:'/fixture/praxismesh', versions:{running:'2.0.0a1',installed:null},
  listen:{url:'http://127.0.0.1:8766',exposure:'loopback-only'},
  service:{manager:'systemd-user',unit:'praxismesh-test.service',managed:true,active:'active',enabled:'enabled',linger:'unknown'},
  problems:[], commands:{health:'praxismesh --data-home /fixture/praxismesh doctor'},
};

test('部署快照显示未知值，检查失败可恢复且不执行维护命令', async ({page}) => {
  const errors:string[]=[];
  const writes:string[]=[];
  let fail=false;
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/api/**',async route=>{
    const request=route.request();
    const path=new URL(request.url()).pathname;
    if(request.method()!=='GET')writes.push(path);
    if(path==='/api/system/deployment'){
      return route.fulfill(fail
        ? {status:503,json:{detail:'部署检查暂不可用'}}
        : {json:snapshot});
    }
    if(path.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:path==='/api/workspaces'?{workspaces:[]}:{capabilities:{}}});
  });
  await page.goto('/?page=settings');
  const panel=page.getByRole('region',{name:'部署与系统'});
  await expect(panel.getByText('2.0.0a1 / 未知',{exact:true})).toBeVisible();
  await expect(panel.getByText('active / enabled / unknown',{exact:true})).toBeVisible();
  await panel.getByText('部署、远程访问与维护命令',{exact:true}).click();
  await expect(panel.getByText(snapshot.commands.health,{exact:true})).toBeVisible();
  fail=true;
  await panel.getByRole('button',{name:'重新检查',exact:true}).click();
  await expect(panel.getByRole('alert')).toContainText('部署检查暂不可用');
  fail=false;
  await panel.getByRole('button',{name:'重新检查',exact:true}).click();
  await expect(panel.getByText('2.0.0a1 / 未知',{exact:true})).toBeVisible();
  await expect(panel.getByRole('alert')).toHaveCount(0);
  expect(errors).toEqual([]);
  expect(writes).toEqual([]);
});
