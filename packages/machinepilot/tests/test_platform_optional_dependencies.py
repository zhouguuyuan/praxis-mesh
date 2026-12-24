"""可选平台依赖不完整时应可诊断，基础命令不依赖平台 extras。"""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
PLATFORM_MODULES = (
    'fastapi', 'uvicorn', 'pydantic', 'apscheduler', 'psutil',
    'watchdog', 'yaml', 'jsonschema', 'httpx',
)


def cli_without(tmp_path, missing, *arguments):
    # 同时模拟模块发现失败与实际导入失败；仅改当前子进程，不动开发环境。
    script = '''
import builtins
import importlib.util
import json
import sys
sys.path.insert(0, sys.argv[1])
missing = set(json.loads(sys.argv[2]))
find_spec = importlib.util.find_spec
real_import = builtins.__import__
def available(name, *args, **kwargs):
    return None if name.split('.')[0] in missing else find_spec(name, *args, **kwargs)
def guarded_import(name, *args, **kwargs):
    if name.split('.')[0] in missing:
        raise ModuleNotFoundError("No module named '" + name + "'", name=name)
    return real_import(name, *args, **kwargs)
importlib.util.find_spec = available
builtins.__import__ = guarded_import
from machinepilot.cli import main
raise SystemExit(main(sys.argv[3:]))
'''
    return subprocess.run(
        [sys.executable, '-I', '-c', script, str(ROOT / 'src'), json.dumps(missing),
         '--home', str(tmp_path / 'control'), *arguments],
        cwd=tmp_path,
        env={**os.environ, 'MACH_PLATFORM_PYTHON': sys.executable},
        capture_output=True, text=True, timeout=20, check=False,
    )


@pytest.mark.parametrize('module', PLATFORM_MODULES)
def test_missing_platform_dependency_has_actionable_cli_error(tmp_path, module):
    result = cli_without(tmp_path, [module], 'plugin', 'list')
    assert result.returncode == 1, result.stdout + result.stderr
    assert 'Traceback' not in result.stderr
    value = json.loads(result.stdout)
    assert value['status'] == 'failed'
    assert module in value['error']
    assert '[platform]' in value['error']
    assert not (tmp_path / 'control').exists()


@pytest.mark.parametrize('arguments', [('--version',), ('--help',), ('clean', '--help')])
def test_base_and_legacy_help_work_without_platform_extras(tmp_path, arguments):
    result = cli_without(tmp_path, PLATFORM_MODULES, *arguments)
    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.strip()
    assert 'Traceback' not in result.stderr
