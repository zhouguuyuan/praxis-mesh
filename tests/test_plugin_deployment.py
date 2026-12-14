"""Explicit marketplace deployment: permissions, snapshots, isolated commands and actual synthetic Runtime consumption."""
import io
import json
from pathlib import Path
import sys
import tarfile

import pytest
from fastapi.testclient import TestClient

from praxismesh.plugins import PluginManager, Registry
from praxismesh.plugins import deployment
from praxismesh.plugins.manifest import PluginError
from praxismesh.runtime import RuntimeRequest, runtime_for, runtime_names
from praxismesh.server import create_app

REVISION = "a" * 40
PERMISSIONS = sorted(deployment.REQUIRED_PERMISSIONS)


@pytest.fixture
def candidate(tmp_path, monkeypatch):
    package = tmp_path / "package"
    package.mkdir()
    (package / "praxismesh-plugin.toml").write_text('''schema_version=1
id="fixture"
name="Standalone project"
version="0.1.0"
description="Synthetic deployment without model calls"
requires_praxismesh=">=2.0.0a1,<3"
permissions=["network","process.execute","workspace.read","workspace.write"]
profiles=[]
[[extensions]]
id="runtime"
point="runtime"
kind="declarative"
handler="capability.call"
[extensions.config]
capability="fixture.runtime"
''')
    (package / "praxismesh-deployment.toml").write_text('''schema_version=1
distribution="fixture"
version="0.1.0"
[runtime]
name="fixture"
module="fixture"
arguments=["sub","--config","{config}","--cwd","{cwd}","--timeout","{timeout}"]
[configuration]
filename="providers.yaml"
content="providers: {}\\n"
''')
    (package / "pyproject.toml").write_text('[project]\nname="fixture"\nversion="0.1.0"\n')
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w:gz") as archive:
        for path in package.iterdir():
            archive.add(path, arcname="root/" + path.name)
    monkeypatch.setattr("praxismesh.plugins.manager.fetch_github", lambda *a, **kw: data.getvalue())
    registry = Registry({"schema": "agentos.plugin-index/1", "plugins": [
        {"id": "fixture", "repository": "example/fixture", "revision": REVISION,
         "version": "0.1.0", "description": "Explicitly selected synthetic source"}]})
    manager = PluginManager(tmp_path / "state")
    calls = []
    def runner(command, *, cwd, log):
        calls.append(command)
        assert cwd.name.startswith("install-")
        assert "packages" not in cwd.parts
        if command[3:5] == ["venv", str(cwd.parent / "venv")]:
            python = cwd.parent / "venv/bin/python"
            python.parent.mkdir(parents=True)
            python.write_text('#!' + sys.executable + '\n'
                'import sys,json,pathlib\n'
                'prompt=sys.stdin.read()\n'
                'pathlib.Path("argv.json").write_text(json.dumps(sys.argv[1:]))\n'
                'print(json.dumps({"status":"success","native_exit_code":0,"response":"fixture","served_model":None}))\n')
            python.chmod(0o700)
    return manager, registry, runner, calls, package


def test_deployment_requires_explicit_grants_before_download(candidate):
    manager, registry, runner, calls, _ = candidate
    with pytest.raises(PluginError, match="explicit"):
        deployment.deploy(manager, registry, "fixture", granted_permissions=[], runner=runner)
    assert calls == []
    assert manager.list() == []


def test_deploy_and_actual_runtime_then_disable(candidate, tmp_path):
    manager, registry, runner, calls, _ = candidate
    result = deployment.deploy(manager, registry, "fixture", granted_permissions=PERMISSIONS, runner=runner)
    assert result["status"] == "installed_unconfigured"
    assert result["plugin"]["enabled"] is True
    assert len(calls) == 3
    assert "--isolated" in calls[1] and "--proxy" in calls[1]
    assert "fixture" in runtime_names(tmp_path / "state")
    project = tmp_path / "project"
    project.mkdir()
    with runtime_for("fixture", tmp_path / "state") as runtime:
        request = RuntimeRequest("run_fixture", "Synthetic task", project)
        runtime.start(request)
        events = list(runtime.events(request.run_id))
        assert runtime.wait(request.run_id).process_exit_code == 0
    assert any(event.kind == "agent.turn_ended" for event in events)
    argv = json.loads((project / "argv.json").read_text())
    assert argv[:4] == ["-I", "-m", "fixture", "sub"]
    assert "--allow-tool" not in argv
    assert "--model" not in argv
    config = Path(result["deployment"]["config"])
    config.write_text("private-user-config")
    repeated = deployment.deploy(manager, registry, "fixture", granted_permissions=PERMISSIONS, runner=runner)
    assert repeated["changed"] is False and len(calls) == 3
    assert config.read_text() == "private-user-config"
    manager.disable("fixture")
    with pytest.raises(ValueError, match="not registered"):
        runtime_for("fixture", tmp_path / "state")
    manager.uninstall("fixture")
    assert config.read_text() == "private-user-config"


def test_install_failure_is_not_enabled_and_keeps_log(candidate):
    manager, registry, _, _, _ = candidate
    def fail(*a, **kw):
        kw["log"].write_text("synthetic install failure")
        raise PluginError("deployment_failed", "synthetic install failure")
    with pytest.raises(PluginError, match="synthetic"):
        deployment.deploy(manager, registry, "fixture", granted_permissions=PERMISSIONS, runner=fail)
    assert manager.get("fixture")["enabled"] is False
    assert list(manager.root.glob("deployments/fixture/*/install.log"))[0].read_text() == "synthetic install failure"


def test_deploy_refuses_unknown_owned_directory(candidate):
    manager, registry, runner, calls, _ = candidate
    root = manager.root / "deployments/fixture/0.1.0"
    root.mkdir(parents=True)
    saved = root / "user-work"
    saved.write_text("retain")
    with pytest.raises(PluginError, match="unknown content"):
        deployment.deploy(manager, registry, "fixture", granted_permissions=PERMISSIONS, runner=runner)
    assert not calls and saved.read_text() == "retain"


def test_adapter_rechecks_disable_at_start(candidate, tmp_path):
    manager, registry, runner, _, _ = candidate
    deployment.deploy(manager, registry, "fixture", granted_permissions=PERMISSIONS, runner=runner)
    project = tmp_path / "project"
    project.mkdir()
    with runtime_for("fixture", tmp_path / "state") as runtime:
        manager.disable("fixture")
        with pytest.raises(PluginError, match="disabled"):
            runtime.start(RuntimeRequest("no_start", "fixture", project))
    assert not (project / "argv.json").exists()


def test_http_marketplace_deploy_reuses_same_service(candidate, tmp_path, monkeypatch):
    manager, registry, runner, _, _ = candidate
    monkeypatch.setattr(deployment, "marketplace", lambda: registry)
    monkeypatch.setattr(deployment, "_run", runner)
    app = create_app(tmp_path / "state", token="fixture-token")
    with TestClient(app, base_url="http://127.0.0.1:8766", headers={"Authorization": "Bearer fixture-token"}) as client:
        assert client.get("/api/plugins/marketplace").json()["plugins"][0]["revision"] == REVISION
        denied = client.post("/api/plugins/fixture/deploy", json={"granted_permissions": []})
        assert denied.status_code >= 400
        response = client.post("/api/plugins/fixture/deploy", json={"granted_permissions": PERMISSIONS})
        assert response.status_code == 201, response.text
        assert response.json()["status"] == "installed_unconfigured"
        assert manager.get("fixture")["enabled"] is True
        assert client.post("/api/plugins/fixture/service/status").status_code >= 400
