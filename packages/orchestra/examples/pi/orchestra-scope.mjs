// Linux/systemd adapter for a trusted local CLI. Process containment, not a sandbox.
import {execFile} from 'node:child_process';
import {randomUUID} from 'node:crypto';
import {promisify} from 'node:util';
import {setTimeout as delay} from 'node:timers/promises';
const exec = promisify(execFile);

// --scope execs this guard in place. An independent session/process group (e.g.
// Pi Bash) still belongs to the cgroup. Never put task text in unit metadata.
const guard = `
import os, select, signal, subprocess, sys, time
owner, unit, *argv = sys.argv[1:]
parent = os.pidfd_open(int(owner))
if os.getppid() != int(owner) or not open('/proc/self/cgroup').read().strip().endswith('/'+unit):
    sys.exit(125)
cancel = False
def stop(*args):
    global cancel
    cancel = True
signal.signal(signal.SIGINT, stop)
child = subprocess.Popen(argv)
fd = os.pidfd_open(child.pid)
ready, _, _ = select.select([parent, fd], [], [], .1)
while not ready and not cancel:
    ready, _, _ = select.select([parent, fd], [], [], .1)
if cancel or parent in ready:
    child.send_signal(signal.SIGINT)
    try: child.wait(timeout=1)
    except subprocess.TimeoutExpired: pass
    if parent in ready or child.poll() is None:
        os.execv('/usr/bin/systemctl', ['systemctl','--user','kill','--signal=KILL',unit])
    sys.exit(130)
sys.exit(child.wait() or 0)
`;

export async function scopedCLI(cli, args, options, prompt, signal, seconds, onStart, onUnknown) {
  signal?.throwIfAborted();
  const unit = `orchestra-${randomUUID()}.scope`;
  const control = (...argv) => exec('/usr/bin/systemctl',['--user',...argv,unit],{timeout:2000});
  // If no user manager is available, fail before launching anything. An
  // unobservable exit *after* launch must instead retain the lease below.
  await control('show','--property=ActiveState');
  signal?.throwIfAborted();
  let leftover=false, timer;
  const kill = () => control('kill','--signal=KILL').catch(()=>{}); // independently verify below
  const result = await new Promise(resolve=>{
    const child = execFile('/usr/bin/systemd-run',['--user','--quiet','--scope',`--unit=${unit}`,
      `--property=RuntimeMaxSec=${seconds+10}`,'--','/usr/bin/python3','-I','-c',guard,String(process.pid),unit,cli,...args],
      {...options,killSignal:'SIGINT'},(error,stdout,stderr)=>{
        signal?.removeEventListener('abort',abort);
        resolve({error,stdout,stderr});
      });
    const abort=()=>{
      child.kill('SIGINT');
      timer=setTimeout(kill,1700);
    };
    signal?.addEventListener('abort',abort,{once:true});
    child.once('spawn',onStart);
    // Descendants may still own output pipes even after the guard exits.
    child.once('exit',()=>{ if(!timer) timer=setTimeout(()=>{leftover=true;void kill();},500); });
    child.stdin.on('error',()=>{});
    child.stdin.end(prompt);
  });
  clearTimeout(timer);
  // CLI close is not a release fence. If the bus goes away retain ownership
  // until it can confirm that this unique unit really drained.
  for(let attempt=0;;attempt++) {
    try {
      const {stdout} = await control('show','--property=ActiveState,ControlGroup');
      if(/^ActiveState=(inactive|failed)$/m.test(stdout) && /^ControlGroup=$/m.test(stdout)) break;
      if(attempt===2){ leftover=true; await kill(); }
    } catch { /* no evidence of stop */ }
    if(attempt===4) onUnknown(unit);
    await delay(attempt<5?60:1000);
  }
  if(leftover || signal?.aborted) result.error = Error('cancelled or residual processes');
  return result;
}
