import json
from pathlib import Path
import sys

import pytest

from praxismesh.runtime import RuntimeRegistry, register_runtime, unregister_runtime, runtime_for, runtime_names
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform


class ThirdPartyRuntime(ClaudeCodeRuntime):
    name = "third-party"


@pytest.fixture
def native_fixture(tmp_path):
    executable = tmp_path / "third-party-cli"
    executable.write_text('#!' + sys.executable + '\nimport sys,json,pathlib\nsys.stdin.read()\npathlib.Path("delivered.txt").write_text("real process")\nprint(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"done"}))\n')
    executable.chmod(0o700)
    return lambda home: ThirdPartyRuntime(home, executable=str(executable))


def test_third_party_uses_public_registry_and_same_platform(tmp_path, native_fixture):
    registry = RuntimeRegistry()
    registry.register("third-party", native_fixture)
    project = tmp_path / "project"
    project.mkdir()
    (project / ".praxismesh.toml").write_text('runtime="third-party"\n')
    with Platform(tmp_path / "data", runtime_registry=registry) as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, "third-party task", acceptance=["delivered"])
        result = api.run(task.id)
        assert result.status == "succeeded"
        assert result.runtime == "third-party"
        assert (project / "delivered.txt").read_text() == "real process"
        assert api.tasks.get(task.id).status == "awaiting_acceptance"
        assert api.runtime_capabilities()[0]["runtime"] == "third-party"
        assert api.events(workspace.id, task_id=task.id)[-1]["kind"] == "run.succeeded"


def test_global_registration_is_explicit_not_import_path(tmp_path, native_fixture):
    register_runtime("third-party", native_fixture)
    try:
        assert "third-party" in runtime_names()
        runtime = runtime_for("third-party", tmp_path)
        assert isinstance(runtime, ThirdPartyRuntime)
        runtime.close()
        with pytest.raises(ValueError, match="overwrite"):
            register_runtime("third-party", native_fixture)
    finally:
        unregister_runtime("third-party")
    with pytest.raises(ValueError):
        runtime_for("third-party", tmp_path)
    with pytest.raises(ValueError):
        register_runtime("module:factory", native_fixture)
    with pytest.raises(ValueError):
        unregister_runtime("claude-code")


def test_unconfigured_factory_is_not_called_by_discovery(tmp_path):
    registry = RuntimeRegistry()
    called = []
    registry.register("external", lambda home: called.append(home), requires_configuration=True)
    assert registry.discover(tmp_path)[0]["installed"] is None
    assert registry.discover(tmp_path, include_unconfigured=False) == []
    assert called == []


def test_capability_negotiation_closes_unusable_instance(tmp_path, native_fixture):
    registry = RuntimeRegistry()
    registry.register("third-party", native_fixture)
    with pytest.raises(NotImplementedError, match="send"):
        registry.create("third-party", tmp_path, required_capabilities=["send"])
    with pytest.raises(ValueError):
        registry.create("third-party", tmp_path, required_capabilities="send")


def test_invalid_adapter_rejected_without_launch(tmp_path):
    registry = RuntimeRegistry()
    registry.register("bad", lambda home: object())
    with pytest.raises(ValueError, match="interface"):
        registry.create("bad", tmp_path)
    assert not (tmp_path / "runs").exists()


def test_single_runtime_producer(tmp_path, native_fixture):
    with pytest.raises(ValueError):
        Platform(tmp_path / "data", runtime_registry=RuntimeRegistry(), runtime_factory=native_fixture)
    assert not (tmp_path / "data").exists()
