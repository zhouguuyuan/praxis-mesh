// Pi workspace adapter. All windows use the same abstract AF_UNIX namespace.
// The caller owns pressure policy; this layer owns cross-window ordering and
// occupancy. A dead window loses its tickets without a daemon or disk cleanup.
import {readFileSync} from 'node:fs';
import {createServer} from 'node:net';
import {randomUUID} from 'node:crypto';

function lock(name) {
  return new Promise((resolve,reject)=>{
    const server=createServer(socket=>socket.destroy());
    server.once('error',reject);
    server.listen('\0'+name,()=>{server.unref();resolve(()=>server.close());});
  });
}

// Prefer the least occupied window, FIFO on ties. Every grant consumes the
// window's ticket, so a batch must rejoin at the tail, even at capacity one.
export function nextWindow(entries) {
  const running=new Map(), queue=[];
  for(const entry of entries){
    const match=/^job-[LH]-(.{13})-/.exec(entry);
    if(match)running.set(match[1],(running.get(match[1])??0)+1);
    if(/^wait-\d{20}-.{13}$/.test(entry))queue.push(entry);
  }
  const count=ticket=>running.get(ticket.slice(-13))??0;
  return queue.sort().sort((a,b)=>count(a)-count(b))[0]?.slice(-13);
}

export function dequeue(group) {
  group.leave?.();
  group.leave=undefined;
}

export async function reserveWindow(name,heavy,{group,signal},check) {
  let unlock;
  try { unlock=await lock(name+'-checking'); }
  catch(error) {
    if(error.code!=='EADDRINUSE')throw error;
    return {error:Error('其他窗口正在核算资源，未派工')};
  }
  try {
    const fair=group&&!heavy;
    if(fair&&!group.leave){
      const time=String(process.hrtime.bigint()).padStart(20,'0');
      group.leave=await lock(`${name}-wait-${time}-${group.id}`);
    }
    const prefix=` @${name}-`;
    const entries=readFileSync('/proc/net/unix','utf8').split('\n')
      .filter(l=>l.includes(prefix)).map(l=>l.slice(l.indexOf(prefix)+prefix.length));
    const jobs=entries.filter(l=>l.startsWith('job-'));
    signal?.throwIfAborted();
    const error=check(jobs.length,jobs.some(l=>l.startsWith('job-H-')));
    if(error)return {error};
    if(fair&&nextWindow(entries)!==group.id)return {error:Error('其他等待窗口优先，未派工')};
    const id=`${name}-job-${heavy?'H':'L'}-${group?.id??'solo'}-${randomUUID()}`;
    const close=await lock(id);
    if(!fair)return {release:close};
    dequeue(group);
    group.running.add(id);
    return {release(){
      close();
      group.running.delete(id);
      for(const wake of group.wake)wake();
    }};
  } finally {unlock();}
}
