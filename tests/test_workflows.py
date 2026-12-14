import json
from pathlib import Path
import sys

import pytest

from praxismesh.cli import main
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def platform(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    executable = tmp_path / "native-fixture"
    executable.write_text('#!' + sys.executable + '\nimport sys,json\nsys.stdin.read()\nprint(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"fixture output"}))\n')
    executable.chmod(0o700)
    factory = lambda name, home, **options: ClaudeCodeRuntime(home, executable=str(executable))
    with Platform(tmp_path / "data", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        yield platform, workspace


def test_explicit_cross_slice_dependency_has_legal_producer(platform):
    api, workspace = platform
    source = api.tasks.create(workspace.id, "produce", context="source-private", acceptance=["produced"])
    target = api.tasks.create(workspace.id, "consume", context="target-private", acceptance=["consumed"])
    assert source.slice_id != target.slice_id
    api.tasks.depend(target.id, source.id, "Public result contract: output.json")
    with pytest.raises(ValueError, match="Explicit task dependencies are not delivered"):
        api.tasks.create_run(target.id, "claude-code")
    produced = api.run(source.id, "claude-code")
    assert produced.status == "succeeded"
    with pytest.raises(ValueError, match="Explicit task dependencies are not delivered"):
        api.tasks.create_run(target.id, "claude-code")
    api.tasks.complete(source.id, {"produced": "fixture producer explicitly accepted"})
    consumed = api.run(target.id, "claude-code")
    assert consumed.status == "succeeded"
    events = api.events(workspace.id, task_id=target.id)
    dependency = next(e for e in events if e["kind"] == "task.dependency_added")
    assert "source-private" not in json.dumps(dependency)
    assert api.tasks.dependencies(target.id)[0]["status"] == "succeeded"


def test_cycles_cross_workspace_and_late_dependencies_rejected(platform, tmp_path):
    api, workspace = platform
    one = api.tasks.create(workspace.id, "one", acceptance=["pass"])
    two = api.tasks.create(workspace.id, "two", acceptance=["pass"])
    three = api.tasks.create(workspace.id, "three", acceptance=["pass"])
    api.tasks.depend(one.id, two.id, "two output")
    api.tasks.depend(two.id, three.id, "three output")
    with pytest.raises(ValueError, match="cycle"):
        api.tasks.depend(three.id, one.id, "cycle")
    with pytest.raises(ValueError):
        api.tasks.depend(one.id, one.id, "self")
    other = tmp_path / "other"
    other.mkdir()
    unrelated = api.workspaces.attach(other)
    outside = api.tasks.create(unrelated.id, "other", acceptance=["pass"])
    with pytest.raises(ValueError):
        api.tasks.depend(three.id, outside.id, "cross workspace")
    api.run(three.id, "claude-code")
    with pytest.raises(ValueError, match="before task execution"):
        api.tasks.depend(three.id, two.id, "late")


def test_builtin_automation_dispatches_same_platform(platform):
    api, workspace = platform
    scheduler = api.automation()
    job = scheduler.create_job("fixture-job", workspace_id=workspace.id, callback="agent_task", trigger="manual",
                               config={"goal": "fixture job", "acceptance": ["pass"], "runtime": "claude-code"})
    assert job["enabled"] is False
    scheduler.set_enabled("fixture-job", True)
    queued = scheduler.manual("fixture-job", request_id="one")
    dispatched = scheduler.tick()
    assert dispatched
    tasks = api.tasks.list(workspace.id)
    assert len(tasks) == 1 and tasks[0].status == "awaiting_acceptance"
    assert api.tasks.runs(tasks[0].id)[0].status == "succeeded"
    scheduler.manual("fixture-job", request_id="one")
    assert scheduler.tick() == []
    assert len(api.tasks.list(workspace.id)) == 1


def test_builtin_automation_uses_same_external_runtime_port(platform):
    api, workspace = platform
    scheduler = api.automation()
    scheduler.create_job("external", workspace_id=workspace.id, callback="agent_task", trigger="manual",
        config={"goal": "external fixture", "acceptance": ["pass"], "runtime": "seatmux", "seatmux_agent": "cc"})
    scheduler.set_enabled("external", True)
    scheduler.manual("external", request_id="one")
    scheduler.tick()
    task = api.tasks.list(workspace.id)[0]
    assert api.tasks.runs(task.id)[0].runtime == "seatmux"
    assert task.status == "awaiting_acceptance"


def test_high_risk_automation_does_not_bypass_domain_approval(platform):
    api, workspace = platform
    scheduler = api.automation()
    scheduler.create_job("high", workspace_id=workspace.id, callback="agent_task", trigger="manual", risk="high",
                         config={"goal": "high risk", "acceptance": ["pass"], "runtime": "claude-code"})
    scheduler.set_enabled("high", True)
    scheduler.manual("high", request_id="one")
    scheduler.tick()
    assert api.tasks.list(workspace.id) == []


def test_cli_automation_is_disabled_by_default(tmp_path, capsys):
    project = tmp_path / "project"
    project.mkdir()
    base = ["--data-home", str(tmp_path / "data")]
    assert main(base + ["workspace", "attach", str(project)]) == 0
    workspace = json.loads(capsys.readouterr().out)
    config = tmp_path / "job.json"
    config.write_text(json.dumps({"goal": "not executed", "acceptance": ["pass"], "runtime": "claude-code"}))
    assert main(base + ["automation", "create", "job", workspace["id"], "--config", str(config)]) == 0
    assert json.loads(capsys.readouterr().out)["enabled"] is False
    assert main(base + ["automation", "tick"]) == 0
    assert json.loads(capsys.readouterr().out) == []


def test_cli_model_requirement_does_not_invoke_provider(tmp_path, capsys):
    features = tmp_path / "features.json"
    features.write_text('{"complexity":"high","risk":"high"}')
    assert main(["--data-home", str(tmp_path / "data"), "models", "suggest", "--features", str(features)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert "super" in json.dumps(result)
    assert "served_model" not in result or result["served_model"] is None
