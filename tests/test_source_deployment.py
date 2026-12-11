"""源码主仓与宿主实例分离；只在临时目录验证，不修改真实宿主。"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
LEGACY_ROOT = ROOT / "legacy"
sys.path.insert(0, str(LEGACY_ROOT))
spec = importlib.util.spec_from_file_location("source_deploy_host", ROOT / "scripts/deploy_host.py")
deploy_host = importlib.util.module_from_spec(spec)
spec.loader.exec_module(deploy_host)

from AgentOS.integrations.claude_code import user_host_install
from AgentOS.environment.deployment import user_host
from AgentOS.environment.deployment.user_host import DeploymentRefused


def test_plan_never_creates_target(tmp_path):
    assert deploy_host.SOURCE_ROOT == ROOT
    assert deploy_host.LEGACY_SOURCE_ROOT == LEGACY_ROOT
    assert user_host._source_package_root(str(ROOT)) == str(LEGACY_ROOT / "AgentOS")
    host = tmp_path / "not-created" / "AgentOS"
    result = deploy_host.deploy(host)
    assert result["status"] == "PLAN_READY"
    assert result["files"] > 200
    assert not host.parent.exists()


def test_deploy_preserves_instance_and_launcher(tmp_path):
    host = tmp_path / "AgentOS"
    (host / "crypto-quant").mkdir(parents=True)
    sentinels = {
        host / "crypto-quant/project.json": b'{"instance":true}',
        host / "llm_gateway/config/providers.live.yaml": b"private config\n",
        host / "llm_gateway/.llm_gateway/ledger.db": b"not-a-source-file",
        host / "agentos": b"existing launcher\n",
        tmp_path / "settings.json": b'{"env":{"keep":"yes"}}',
    }
    for file, content in sentinels.items():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_bytes(content)
    result = deploy_host.deploy(host, apply=True)
    assert result["status"] == "DEPLOYED"
    package = host / "shared/AgentOS"
    assert (package / "__init__.py").is_file()
    assert not (package / "configs").exists()
    assert not (package / "tests").exists()
    assert not (package / "llm_gateway").exists()
    for file, content in sentinels.items():
        assert file.read_bytes() == content
    second = deploy_host.deploy(host, apply=True)
    assert second["status"] == "DEPLOYED"
    assert second["changed_count"] == 0
    env = {**os.environ, "PYTHONPATH": str(package.parent)}
    env.pop("AGENTOS_PACKAGE", None)
    process = subprocess.run([sys.executable, "-c", "from AgentOS.core import schema; assert schema.load('mission')"],
                             cwd=tmp_path, env=env, capture_output=True, text=True)
    assert process.returncode == 0, process.stderr
    rollback = deploy_host.rollback_deployment(str(package), result["build_id"])
    assert rollback["status"] == "ROLLED_BACK"
    for file, content in sentinels.items():
        assert file.read_bytes() == content


def test_default_prefers_shared_package_and_keeps_legacy(tmp_path, monkeypatch):
    monkeypatch.delenv("AGENTOS_PACKAGE", raising=False)
    host = tmp_path / "AgentOS"
    old = host / "crypto-quant/AgentOS"
    old.mkdir(parents=True)
    (old / "__init__.py").write_text("")
    assert user_host_install._resolve_package_root(str(host))["root"] == str(old)
    shared = host / "shared/AgentOS"
    shared.mkdir(parents=True)
    (shared / "__init__.py").write_text("")
    result = user_host_install._resolve_package_root(str(host))
    assert result["root"] == str(shared)
    assert result["rel"] == "shared/AgentOS"
    source = user_host_install._resolve_source(str(ROOT))
    assert source["handoff_bytes"] == (ROOT / ".claude/skills/handoff/SKILL.md").read_bytes()


def test_symlink_target_refused(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    host = tmp_path / "AgentOS"
    host.symlink_to(actual, target_is_directory=True)
    with pytest.raises(DeploymentRefused):
        deploy_host.deploy(host, apply=True)
