import {test, expect} from '@playwright/test';

const snapshot = {
  schema:'praxismesh.deployment/1', scenario:'headless', install_method:'wheel',
  data_home:'/fixture/praxismesh', versions:{running:'2.0.0a1',installed:null},
  listen:{url:'http://127.0.0.1:8766',exposure:'loopback-only'},
  service:{manager:'systemd-user',unit:'praxismesh-test.service',managed:true,active:'active',enabled:'enabled',linger:'unknown'},
  problems:[], commands:{health:'praxismesh --data-home /fixture/praxismesh doctor'},
};

test('Deployment shows unknown values and recovers without running maintenance commands', async ({page}) => {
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
        ? {status:503,json:{detail:'Deployment check temporarily unavailable'}}
        : {json:snapshot});
    }
    if(path.endsWith('/stream'))return route.fulfill({contentType:'text/event-stream',body:': fixture\n\n'});
    return route.fulfill({json:path==='/api/workspaces'?{workspaces:[]}:{capabilities:{}}});
  });
  await page.goto('/?page=settings');
  const panel=page.getByRole('region',{name:'Deployment and system'});
  await expect(panel.getByText('2.0.0a1 / unknown',{exact:true})).toBeVisible();
  await expect(panel.getByText('active / enabled / unknown',{exact:true})).toBeVisible();
  await panel.getByText('Deployment, remote access and maintenance commands',{exact:true}).click();
  await expect(panel.getByText(snapshot.commands.health,{exact:true})).toBeVisible();
  fail=true;
  await panel.getByRole('button',{name:'Check again',exact:true}).click();
  await expect(panel.getByRole('alert')).toContainText('Deployment check temporarily unavailable');
  fail=false;
  await panel.getByRole('button',{name:'Check again',exact:true}).click();
  await expect(panel.getByText('2.0.0a1 / unknown',{exact:true})).toBeVisible();
  await expect(panel.getByRole('alert')).toHaveCount(0);
  expect(errors).toEqual([]);
  expect(writes).toEqual([]);
});
