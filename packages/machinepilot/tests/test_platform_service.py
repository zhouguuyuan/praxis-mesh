import os
from pathlib import Path
import uuid

import pytest

from machinepilot.core.execution import Executor
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource,wait


def systemctl(*args):
    return run_process(['/usr/bin/systemctl','--user',*args],timeout=20)


def test_real_isolated_user_service_recovery_and_cooldown(tmp_path):
    if systemctl('show-environment')['returncode']:
        pytest.skip('当前环境无可用 user systemd；不能用 fake 状态冒充真实服务恢复')
    name='mach-fixture-'+uuid.uuid4().hex+'.service'
    path=Path.home()/'.config/systemd/user'/name
    text='[Unit]\nDescription=MachinePilot isolated verification fixture\n[Service]\nType=simple\nExecStart=/usr/bin/sleep 120\nNoNewPrivileges=true\nProtectSystem=strict\nPrivateTmp=true\nTimeoutStopSec=2\n'
    with path.open('x') as stream:stream.write(text)
    executor=None
    try:
        assert systemctl('daemon-reload')['returncode']==0
        layout=Layout.resolve(tmp_path/'control')
        resource(layout,'smart-service',tmp_path,{'unit':name,'cooldown_seconds':3600},{'service_restart':True})
        executor=Executor(layout)
        plan=executor.plan('fixture')
        assert plan.actions==[{'type':'service','operation':'start'}],plan
        result=wait(layout,executor.submit('fixture',plan=plan.model_dump())['run_id'])
        assert result['status']=='success',result
        assert systemctl('is-active',name)['stdout'].strip()=='active'
        assert result['result']['data']['after']['verification']=='service-state-only'
        # 停止的仅是本测试创建的唯一 service；再次恢复应受既有冷却门阻断。
        assert systemctl('stop',name)['returncode']==0
        retry=wait(layout,executor.submit('fixture')['run_id'])
        assert retry['status']=='blocked' and '冷却' in retry['result']['error'],retry
        assert systemctl('is-active',name)['stdout'].strip()=='inactive'
    finally:
        if executor:executor.close()
        stopped=systemctl('stop',name)
        assert stopped['returncode']==0,stopped
        if path.read_text()!=text:raise AssertionError('fixture unit 被外部替换，保留文件，不删除用户工作')
        path.unlink()
        assert systemctl('daemon-reload')['returncode']==0
