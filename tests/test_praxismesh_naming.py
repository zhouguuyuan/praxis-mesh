"""Naming uses actual package/entry points, not old-package aliases as migration, without models."""
import importlib.util
import os
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_distribution_only_exposes_canonical_package_and_command():
    metadata = tomllib.loads((ROOT / 'pyproject.toml').read_text())
    assert metadata['project']['name'] == 'praxismesh'
    assert metadata['project']['scripts'] == {'praxismesh': 'praxismesh.cli:main'}
    assert set(metadata['tool']['setuptools']['package-data']) == {'praxismesh'}
    assert metadata['tool']['setuptools']['packages']['find'] == {
        'where': ['.'], 'include': ['praxismesh', 'praxismesh.*'], 'namespaces': False,
    }
    assert not (ROOT / 'src').exists()
    assert not (ROOT / 'AgentOS').exists()
    assert metadata['tool']['pytest']['ini_options']['pythonpath'] == ['.']
    for retired in ('legacy', 'scripts/deploy_host.py', 'tests/test_source_deployment.py',
                    '.claude/skills/agentos', '.claude/skills/handoff'):
        assert not (ROOT / retired).exists(), retired
    assert (ROOT / 'praxismesh' / '__init__.py').is_file()
    assert not (ROOT / 'src' / 'agentos').exists()
    assert importlib.util.find_spec('agentos') is None


def test_source_and_module_entrypoints_use_same_canonical_cli(tmp_path):
    launcher = ROOT / 'scripts' / 'praxismesh'
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    assert not (ROOT / 'agentos').exists()
    env = os.environ | {'PYTHONPATH': str(ROOT)}
    for command in ([sys.executable, str(launcher), '--help'],
                    [sys.executable, '-m', 'praxismesh', '--help']):
        result = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True, timeout=20, check=False)
        assert result.returncode == 0, result.stderr
        assert 'praxismesh' in result.stdout and 'PraxisMesh' in result.stdout
    assert not (tmp_path / 'platform.sqlite3').exists()


def test_new_data_home_is_explicit_and_does_not_move_legacy_state(tmp_path, monkeypatch):
    from praxismesh.core.store import data_home

    xdg = tmp_path / 'xdg'
    legacy = xdg / 'agentos'
    legacy.mkdir(parents=True)
    sentinel = legacy / 'user-artifact.txt'
    sentinel.write_text('Original data retained')
    monkeypatch.delenv('PRAXISMESH_DATA_HOME', raising=False)
    monkeypatch.setenv('XDG_DATA_HOME', str(xdg))
    monkeypatch.setenv('AGENTOS_DATA_HOME', str(legacy))
    assert data_home() == xdg / 'praxismesh'
    assert not (xdg / 'praxismesh').exists()
    assert sentinel.read_text() == 'Original data retained'
    assert data_home(legacy) == legacy
    monkeypatch.setenv('PRAXISMESH_DATA_HOME', str(tmp_path / 'selected'))
    assert data_home() == tmp_path / 'selected'


def test_project_configuration_uses_only_new_filename(tmp_path, monkeypatch):
    from praxismesh.config import resolve

    # Legacy files no longer affect the platform; never delete/automatically rewrite user files.
    (tmp_path / '.agentos.toml').write_text('timeout = 111\n')
    (tmp_path / '.praxismesh.toml').write_text('timeout = 222\n')
    monkeypatch.setenv('PRAXISMESH_DATA_HOME', str(tmp_path / 'state'))
    result = resolve(tmp_path / 'state', tmp_path)
    assert result['timeout'] == 222
    assert (tmp_path / '.agentos.toml').read_text() == 'timeout = 111\n'
