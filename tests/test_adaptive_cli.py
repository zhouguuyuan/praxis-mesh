"""Explicit CLI/SDK route bindings consume actual platform services without model requests."""
import json
from pathlib import Path
import sys

import pytest

from praxismesh.cli import main
from praxismesh.orchestration import ProgramBinding, TaskFeatures
from praxismesh.sdk import Platform


@pytest.fixture
def scope(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    executable = tmp_path / "claude"
    executable.write_text("#!" + sys.executable + '\nimport sys,json\nsys.stdin.read()\nprint(json.dumps({"type":"result","subtype":"success","is_error":False}))\n')
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, "route synthetic input", acceptance=["domain evidence"])
        features = tmp_path / "features.json"
        bindings = tmp_path / "bindings.json"
        features.write_text(json.dumps({"complexity": "low", "risk": "low"}))
        bindings.write_text(json.dumps({"sub": {"runtime": "claude-code", "options": {"timeout": 5}}}))
        command = ["--data-home", str(api.store.home), "run-adaptive", task.id,
                   "--features", str(features), "--bindings", str(bindings)]
        yield api, workspace, task, features, bindings, command


def test_cli_adaptive_dispatches_once_without_claiming_task_acceptance(scope, capsys):
    api, workspace, task, _, _, command = scope
    assert main(command) == 0
    run = json.loads(capsys.readouterr().out)
    assert run["status"] == "succeeded" and run["runtime"] == "claude-code"
    assert len(api.tasks.runs(task.id)) == 1
    assert api.tasks.get(task.id).status == "awaiting_acceptance"
    events = api.events(workspace.id, task_id=task.id)
    selected = next(e["payload"] for e in events if e["kind"] == "route.selected")
    assert selected["tier"] == "sub" and selected["fit_status"] == "unknown"
    assert selected["estimated_cost_usd"] is None
    assert "options" not in json.dumps(events)


@pytest.mark.parametrize("features,bindings", [
    ({"complexity": "high"}, {"sub": {"runtime": "claude-code"}}),
    ({"budget_usd": 0.01}, {"sub": {"runtime": "claude-code"}}),
    ({"history": [{"kind": "permission", "native_started": True}]}, {"sub": {"runtime": "claude-code"}}),
    ({"history": [{"kind": "capacity", "native_started": True}]}, {"sub": {"runtime": "claude-code"}}),
    ({}, {"sub": {"runtime": "claude-code", "options": {"executable": "/bin/sh"}}}),
    ({}, {"sub": {"runtime": "claude-code", "options": {"terminal": True}}}),
    ({"deterministic": True}, {"sub": {"runtime": "claude-code"}}),
])
def test_unmet_or_unauthorized_route_does_not_invent_fallback(scope, capsys, features, bindings):
    api, _, task, features_file, bindings_file, command = scope
    features_file.write_text(json.dumps(features))
    bindings_file.write_text(json.dumps(bindings))
    assert main(command) == 2
    assert json.loads(capsys.readouterr().err)["error"]
    assert api.tasks.runs(task.id) == []


def test_sdk_deterministic_binding_does_not_call_model(scope, tmp_path):
    api, workspace, task, _, _, _ = scope
    artifact = tmp_path / "result.txt"

    def program():
        artifact.write_text("actual deterministic artifact")
        return {"path": str(artifact), "actual_content": artifact.read_text()}

    run = api.run_adaptive(task.id, TaskFeatures(deterministic=True),
                           bindings={"deterministic": ProgramBinding("write_artifact", program)})
    assert run.status == "succeeded" and run.process_exit_code is None
    assert run.result["output"]["actual_content"] == artifact.read_text()
    assert api.tasks.get(task.id).status == "awaiting_acceptance"
    assert "route.dispatched" in {e["kind"] for e in api.events(workspace.id, task_id=task.id)}
