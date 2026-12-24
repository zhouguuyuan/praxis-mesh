import json
import os
from pathlib import Path
import socket
import tempfile

import pytest

from machinepilot.config import ConfigError
from machinepilot.core.application import Application
from machinepilot.core.compose_broker import contract,broker
from machinepilot.core.service_broker import command
from machinepilot.layout import Layout
from test_platform_execution import resource,wait


def test_compose_protocol_fixture_recovers_only_registered_existing_container(tmp_path,monkeypatch):
    runtime=Path('/run/user')/str(os.getuid())
    if not runtime.is_dir():pytest.skip('缺少用户 runtime 目录；不能虚报 rootless Docker 契约验收')
    root=tmp_path/'project';root.mkdir();compose=root/'compose.yaml';compose.write_text('services:\n  fixture:\n    image: fixture-not-pulled\n')
    state=tmp_path/'container-state';state.write_text('exited');log=tmp_path/'commands.jsonl';secure=tmp_path/'rootless';secure.write_text('yes')
    docker=tmp_path/'docker'
    docker.write_text('''#!/usr/bin/python3
import json,sys
from pathlib import Path
args=sys.argv[1:]
with Path(LOG).open('a') as out:out.write(json.dumps(args)+'\\n')
a=args[4:]
if a[0]=='info':print(json.dumps(['name=rootless'] if Path(SECURE).read_text()=='yes' else ['name=seccomp']))
elif a[0]=='ps':print('a'*64)
elif a[0]=='inspect':print(json.dumps({'ID':'a'*64,'State':Path(STATE).read_text(),'Labels':{'com.docker.compose.project':'fixture-project','com.docker.compose.service':'fixture','com.docker.compose.project.config_files':COMPOSE}}))
elif a[:2]==['container','start']:Path(STATE).write_text('running');print('a'*64)
else:sys.exit(9)
'''.replace('LOG',repr(str(log))).replace('SECURE',repr(str(secure))).replace('STATE',repr(str(state))).replace('COMPOSE',repr(str(compose))))
    docker.chmod(0o700);monkeypatch.setenv('PATH',str(tmp_path)+':'+os.environ['PATH'])
    app=Application(Layout.resolve(tmp_path/'control'))
    with tempfile.TemporaryDirectory(prefix='mach-compose-fixture-',dir=runtime) as directory:
        path=Path(directory)/'docker.sock';sock=socket.socket(socket.AF_UNIX);sock.bind(str(path))
        saved=resource(app.layout,'smart-service',root,{'backend':'compose','compose_file':str(compose),'compose_project':'fixture-project','service':'fixture','docker_host':'unix://'+str(path),'cooldown_seconds':60}, {'read_content':True,'service_restart':True})
        try:
            plan=app.plan('fixture');assert plan['actions'][0]['operation']=='start'
            result=wait(app.layout,app.submit('fixture',plan=plan)['run_id'])
            assert result['status']=='success',result
            assert state.read_text()=='running'
            assert app.plan('fixture')['status']=='unchanged'
            # socket/任意命令不交给 worker；仅白名单固定操作。
            with broker(saved,write=False) as endpoint:
                with pytest.raises(ConfigError):command(endpoint,['docker','compose','--file',str(compose),'exec','fixture','sh'])
                with pytest.raises(ConfigError):command(endpoint,['docker','compose','--file',str(compose),'start','fixture'])
            secure.write_text('no')
            with pytest.raises(ConfigError,match='rootless'):app.plan('fixture')
            calls=[json.loads(line)[4:] for line in log.read_text().splitlines()]
            assert all(args[0] in {'info','ps','inspect','container'} for args in calls)
            assert sum(args[:2]==['container','start'] for args in calls)==1
            saved.policy['docker_host']='unix:///var/run/docker.sock'
            with pytest.raises(ConfigError,match='rootless'):contract(saved)
        finally:app.close();sock.close()
