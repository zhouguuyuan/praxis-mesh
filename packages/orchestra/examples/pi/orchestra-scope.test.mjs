import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync,mkdtempSync,rmSync,existsSync} from 'node:fs';
import {setTimeout as delay} from 'node:timers/promises';
import {scopedCLI} from './orchestra-scope.mjs';

const options={encoding:'utf8',cwd:process.cwd(),maxBuffer:1024};
const run=(script,abort)=>scopedCLI('/usr/bin/python3',['-I','-c',script],options,'test $HOME',abort.signal,6,()=>{},console.error);
test('scope passes pipes unchanged', {timeout:10000},async()=>{
  const r=await run('import sys;print(sys.stdin.read())',new AbortController());
  assert.equal(r.error,null,r.stderr);
  assert.equal(r.stdout,'test $HOME\n');
});
for (const cancel of [true,false]) test(`separate session cannot outlive release, cancel=${cancel}`,{timeout:12000},async t=>{
  const dir=mkdtempSync('.scope-test-');
  t.after(()=>rmSync(dir,{recursive:true}));
  const abort=new AbortController();
  const file=dir+'/writes';
  const script=`import os,signal,time
os.setsid()
signal.signal(signal.SIGINT,signal.SIG_IGN)
with open('${file}','w') as f:
 for i in range(250):
  f.write('x');f.flush();time.sleep(.02)`;
  const result=run(`import subprocess,sys,time,signal,os
p=subprocess.Popen([sys.executable,'-c',${JSON.stringify(script)}],stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,stdin=subprocess.DEVNULL)
while not os.path.exists('${file}'): time.sleep(.01)
${cancel?'signal.signal(signal.SIGINT,signal.SIG_IGN);time.sleep(8)':''}`,abort);
  for(let i=0;!existsSync(file)&&i<150;i++) await delay(20);
  if(cancel)abort.abort();
  const r=await result;
  assert.ok(r.error);
  const writes=readFileSync(file,'utf8');
  assert.ok(writes.length>0&&writes.length<200);
  await delay(150);
  assert.equal(readFileSync(file,'utf8'),writes);
});
