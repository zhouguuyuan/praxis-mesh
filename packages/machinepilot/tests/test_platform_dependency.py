import csv
import io
from pathlib import Path
import zipfile

import pytest

from machinepilot.core.execution import Executor
from machinepilot.layout import Layout
from machinepilot.process import run_process
from test_platform_execution import resource,wait


def wheel(directory,version):
    files={'machfixture/__init__.py':'__version__ = '+repr(version)+'\n',
           'machfixture-'+version+'.dist-info/METADATA':'Metadata-Version: 2.1\nName: machfixture\nVersion: '+version+'\n',
           'machfixture-'+version+'.dist-info/WHEEL':'Wheel-Version: 1.0\nGenerator: fixture\nRoot-Is-Purelib: true\nTag: py3-none-any\n'}
    record='machfixture-'+version+'.dist-info/RECORD'
    stream=io.StringIO();writer=csv.writer(stream)
    for name in [*files,record]:writer.writerow([name,'',''])
    files[record]=stream.getvalue()
    with zipfile.ZipFile(directory/('machfixture-'+version+'-py3-none-any.whl'),'w') as archive:
        for name,content in files.items():archive.writestr(name,content)


@pytest.mark.parametrize('validation_ok',[True,False])
def test_real_offline_uv_update_validation_and_undo(tmp_path,validation_ok):
    root=tmp_path/'project';root.mkdir();wheels=root/'wheels';wheels.mkdir()
    wheel(wheels,'1.0.0');wheel(wheels,'1.0.1')
    project='[project]\nname="fixture-project"\nversion="0.1.0"\nrequires-python=">=3.14"\ndependencies=["machfixture==1.0.0"]\n[tool.uv]\npackage=false\nno-index=true\nfind-links=["wheels"]\n'
    (root/'pyproject.toml').write_text(project)
    initial=run_process(['uv','sync','--offline','--directory',str(root),'--python','/usr/bin/python3'],timeout=45)
    assert initial['returncode']==0,initial
    before={name:(root/name).read_bytes() for name in ('pyproject.toml','uv.lock')}
    validation="import machfixture; assert machfixture.__version__ == '1.0.1'" if validation_ok else 'raise SystemExit(23)'
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-dependency',root,{'manager':'uv','target_versions':{'machfixture':'1.0.1'},'validation_commands':[['{python}','-c',validation]]},{'read_content':True,'dependency_update':True,'restore':True})
    executor=Executor(layout)
    try:
        result=wait(layout,executor.submit('fixture')['run_id'])
        if not validation_ok:
            assert result['status']=='failed',result
            assert {name:(root/name).read_bytes() for name in before}==before
        else:
            assert result['status']=='success',result
            assert '1.0.1' in (root/'pyproject.toml').read_text()
            # 平台承诺应用声明/锁文件，不暗中替换正在使用的源 venv。
            old=run_process([str(root/'.venv/bin/python'),'-I','-c','import machfixture;print(machfixture.__version__)'])
            assert old['stdout'].strip()=='1.0.0'
            restored=wait(layout,executor.submit('fixture',source_run=result['id'])['run_id'])
            assert restored['status']=='success',restored
            assert {name:(root/name).read_bytes() for name in before}==before
    finally:executor.close()


@pytest.mark.parametrize('validation_ok',[True,False])
def test_real_offline_pip_update_validation_and_undo(tmp_path,validation_ok):
    root=tmp_path/'project';root.mkdir();wheels=root/'wheels';wheels.mkdir()
    wheel(wheels,'1.0.0');wheel(wheels,'1.0.1')
    requirements='--no-index\n--find-links wheels\nmachfixture==1.0.0\n'
    (root/'requirements.txt').write_text(requirements)
    validation="import machfixture; assert machfixture.__version__ == '1.0.1'" if validation_ok else 'raise SystemExit(23)'
    layout=Layout.resolve(tmp_path/'control')
    resource(layout,'smart-dependency',root,{'manager':'pip','target_versions':{'machfixture':'1.0.1'},'validation_commands':[['{python}','-c',validation]]},{'read_content':True,'dependency_update':True,'restore':True})
    executor=Executor(layout)
    try:
        result=wait(layout,executor.submit('fixture')['run_id'])
        if not validation_ok:
            assert result['status']=='failed',result
            assert (root/'requirements.txt').read_text()==requirements
            assert result['result']['data']['steps'][-1]['returncode']==23,result
        else:
            assert result['status']=='success',result
            assert 'machfixture==1.0.1' in (root/'requirements.txt').read_text()
            assert 'candidate-' not in (root/'requirements.txt').read_text()
            assert not (root/'.venv').exists()
            restored=wait(layout,executor.submit('fixture',source_run=result['id'])['run_id'])
            assert restored['status']=='success',restored
            assert (root/'requirements.txt').read_text()==requirements
    finally:executor.close()
