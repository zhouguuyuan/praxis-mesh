import json
from pathlib import Path
import shutil

import pytest
from fastapi.testclient import TestClient

from machinepilot.api.server import create_app
from machinepilot.core.application import Application
from machinepilot.core.catalog import Catalog
from machinepilot.layout import Layout
from machinepilot.process import run_process
from machinepilot.config import ConfigError
from test_platform_core import extension
from test_platform_execution import resource,wait
from test_platform_api import mutation


def test_bundled_real_plugin_and_policy_pack_registration(tmp_path):
    app=Application(Layout.resolve(tmp_path/'control'))
    with TestClient(create_app(application=app),base_url='http://127.0.0.1') as client:
        header=mutation(client)
        for source in ('bundled:plugins/directory-count','bundled:policy-packs/host-health'):
            result=client.post('/api/plugins/install',headers=header,json={'source':source})
            assert result.status_code==200,result.text
        root=tmp_path/'files';root.mkdir();(root/'a').write_text('fixture')
        resource(app.layout,'smart-directory-count',root,{}, {})
        actual=wait(app.layout,app.submit('fixture')['run_id'])
        assert actual['status']=='success' and actual['result']['data']['count']==1,actual
        proposal=client.get('/api/packs/smart-host-health-pack').json()
        assert proposal['resources'][0]['enabled'] is False
        created=client.post('/api/packs/smart-host-health-pack/register',headers=header,json={}).json()
        assert created['status']=='success',created
        saved=app.registry.get('host-health')
        assert not saved.enabled and not saved.permissions.ai and not saved.permissions.write
        assert app.catalog.list()[0]['id'] # 安装包不会执行或激活新自动化


def test_pack_rejects_private_paths_permissions_and_scripts(tmp_path):
    catalog=Catalog(Layout.resolve(tmp_path/'control'))
    from machinepilot.core.catalog import BUILTINS
    original=BUILTINS.parent/'marketplace/examples/policy-packs/host-health'
    for field,value in [('permissions',{'write':True}),('path','/private/data'),('enabled',True)]:
        source=tmp_path/field;shutil.copytree(original,source)
        data=json.loads((source/'pack.json').read_text());data['resources'][0][field]=value
        (source/'pack.json').write_text(json.dumps(data))
        with pytest.raises(ConfigError):catalog.install(source)
    bad=tmp_path/'script';shutil.copytree(original,bad);(bad/'install.sh').write_text('exit 0')
    with pytest.raises(ConfigError):catalog.install(bad)


def test_github_fixed_commit_upgrade_rollback_and_remote_symlink_rejection(tmp_path,monkeypatch):
    source=extension(tmp_path/'source')
    def git(*args):
        result=run_process(['git','-C',str(source),*args]);assert result['returncode']==0,result
        return result['stdout'].strip()
    git('init');git('config','user.name','Fixture');git('config','user.email','fixture@example.invalid');git('add','.');git('commit','-m','fixture one');one=git('rev-parse','HEAD')
    (source/'plugin.toml').write_text((source/'plugin.toml').read_text().replace('1.0.0','1.1.0'));git('add','.');git('commit','-m','fixture two');two=git('rev-parse','HEAD')
    import machinepilot.core.catalog as module
    actual=module.run_process
    def local_transport(argv,**kwargs):
        argv=list(argv)
        if 'clone' in argv:argv[argv.index('--')+1]=source.as_uri()
        return actual(argv,**kwargs)
    monkeypatch.setattr(module,'run_process',local_transport)
    catalog=Catalog(Layout.resolve(tmp_path/'control'))
    url='https://github.com/fixture/extension'
    assert catalog.install(url,ref=one)['commit']==one
    assert catalog.install(url,ref=two)['commit']==two
    catalog.rollback('smart-fixture');catalog.activate('smart-fixture')
    assert catalog.directory('smart-fixture').name=='1.0.0'
    catalog.uninstall('smart-fixture')
    with pytest.raises(ConfigError):catalog.install(url,ref='--help')
    (source/'external-link').symlink_to('/tmp');git('add','.');git('commit','-m','fixture bad link');bad=git('rev-parse','HEAD')
    with pytest.raises(ConfigError,match='符号链接'):catalog.install(url,ref=bad)
