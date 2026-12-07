import io
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tarfile
import threading

import pytest

from machinepilot.core.execution import Executor
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource, wait


def package(version):
    output=io.BytesIO()
    manifest=json.dumps({'name':'machfixture','version':version,'scripts':{'postinstall':'node -e "require(\'fs\').writeFileSync(\'HOOK-RAN\',\'bad\')"'}}).encode()
    with tarfile.open(fileobj=output,mode='w:gz') as archive:
        info=tarfile.TarInfo('package/package.json');info.size=len(manifest)
        archive.addfile(info,io.BytesIO(manifest))
    return output.getvalue()


@pytest.mark.parametrize('validation_ok',[True,False])
def test_real_npm_local_registry_update_and_undo(tmp_path,validation_ok):
    tarballs={version:package(version) for version in ('1.0.0','1.0.1')}
    seen=[]
    class Registry(BaseHTTPRequestHandler):
        def log_message(self,*args):pass
        def do_GET(self):
            seen.append(self.path)
            if self.path=='/machfixture':
                data=json.dumps({'name':'machfixture','dist-tags':{'latest':'1.0.1'},'versions':{version:{'name':'machfixture','version':version,'dist':{'tarball':f'http://127.0.0.1:{self.server.server_port}/{version}.tgz'}} for version in tarballs}}).encode()
                content_type='application/json'
            elif self.path.removeprefix('/').removesuffix('.tgz') in tarballs:
                data=tarballs[self.path.removeprefix('/').removesuffix('.tgz')];content_type='application/octet-stream'
            else:self.send_error(404);return
            self.send_response(200);self.send_header('Content-Type',content_type);self.send_header('Content-Length',str(len(data)));self.end_headers();self.wfile.write(data)
    server=ThreadingHTTPServer(('127.0.0.1',0),Registry)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    executor=None
    try:
        root=tmp_path/'project';root.mkdir()
        (root/'package.json').write_text(json.dumps({'name':'fixture-project','version':'1.0.0','private':True,'dependencies':{'machfixture':'1.0.0'}}))
        (root/'.npmrc').write_text(f'registry=http://127.0.0.1:{server.server_port}\naudit=false\nfund=false\n')
        initial=run_process(['npm','install','--ignore-scripts','--prefix',str(root),'--cache',str(tmp_path/'initial-cache')],cwd=root,timeout=45)
        assert initial['returncode']==0,initial
        before={name:(root/name).read_bytes() for name in ('package.json','package-lock.json')}
        validation="if(require('machfixture/package.json').version!=='1.0.1')process.exit(24)" if validation_ok else 'process.exit(23)'
        layout=Layout.resolve(tmp_path/'control')
        resource(layout,'smart-dependency',root,{'manager':'npm','target_versions':{'machfixture':'1.0.1'},'validation_commands':[['node','-e',validation]]},{'read_content':True,'dependency_update':True,'restore':True,'network':True})
        executor=Executor(layout)
        result=wait(layout,executor.submit('fixture')['run_id'])
        assert not list(root.rglob('HOOK-RAN'))
        assert json.loads((root/'node_modules/machfixture/package.json').read_text())['version']=='1.0.0'
        if validation_ok:
            assert result['status']=='success',result
            assert '1.0.1' in (root/'package-lock.json').read_text()
            restored=wait(layout,executor.submit('fixture',source_run=result['id'])['run_id'])
            assert restored['status']=='success',restored
        else:
            assert result['status']=='failed',result
            assert result['result']['data']['steps'][-1]['returncode']==23,result
        assert {name:(root/name).read_bytes() for name in before}==before
        assert '/1.0.1.tgz' in seen
        assert not any('audit' in path for path in seen)
    finally:
        if executor:executor.close()
        server.shutdown();server.server_close();thread.join(timeout=5)
