"""daemon 的只读挂载边界之外启动独立 bwrap worker；取消时停止自己的唯一 transient unit。"""
import os
import uuid

from machinepilot.config import ConfigError
from machinepilot.process import run_process


def run(argv, *, input_text, env, timeout, max_output_bytes, cancel_event):
    owner=os.environ.get('MACH_DAEMON_UNIT')
    if not owner:
        return run_process(argv,input_text=input_text,env=env,timeout=timeout,max_output_bytes=max_output_bytes,cancel_event=cancel_event)
    if owner!='mach-clean-web.service':raise ConfigError('未知 daemon owner，拒绝启动 transient worker')
    unit='mach-worker-'+uuid.uuid4().hex+'.service'
    command=['/usr/bin/systemd-run','--user','--quiet','--pipe','--wait','--collect','--service-type=exec','--unit='+unit,
             '--property=BindsTo='+owner,'--property=After='+owner,'--property=KillMode=control-group',
             '--property=MemoryMax=768M','--property=CPUQuota=100%','--property=TimeoutStopSec=5s',
             '--property=RuntimeMaxSec='+str(timeout+5)+'s','--property=UMask=0077','--working-directory=/']
    # -E NAME 从客户环境继承值，命令行只含变量名，不将凭据值暴露在 argv。
    command.extend('-E'+name for name in env)
    client_env={**env,'XDG_RUNTIME_DIR':os.environ.get('XDG_RUNTIME_DIR','/run/user/'+str(os.getuid()))}
    if os.environ.get('DBUS_SESSION_BUS_ADDRESS'):client_env['DBUS_SESSION_BUS_ADDRESS']=os.environ['DBUS_SESSION_BUS_ADDRESS']
    try:
        return run_process([*command,'--',*argv],input_text=input_text,env=client_env,timeout=timeout,max_output_bytes=max_output_bytes,cancel_event=cancel_event)
    finally:
        stopped=run_process(['/usr/bin/systemctl','--user','stop',unit],timeout=10,max_output_bytes=4096)
        if stopped['returncode']:
            active=run_process(['/usr/bin/systemctl','--user','is-active',unit],timeout=5,max_output_bytes=4096)
            if active['stdout'].strip() in {'active','activating','deactivating'}:
                raise ConfigError('transient worker 停止未确认：'+unit+'；不要重放任务')
