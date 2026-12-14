"""A real local synthetic process consumes onboarding tasks; no external model or content-quality acceptance."""
import sys

import pytest

from praxismesh.runtime import RuntimeRegistry
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform


class GuideFixtureRuntime(ClaudeCodeRuntime):
    name = "project-guide-fixture"


@pytest.mark.parametrize("write_document", [True, False])
def test_onboarding_consumes_task_once_through_native_runtime(tmp_path, write_document):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".git").mkdir()
    counter = tmp_path / "native_calls"
    executable = tmp_path / "guide-fixture-cli"
    executable.write_text(
        f"#!{sys.executable}\n"
        "import json, pathlib, sys\n"
        "prompt = sys.stdin.read()\n"
        "assert 'PRAXISMESH_PROJECT.md' in prompt\n"
        f"counter = pathlib.Path({str(counter)!r})\n"
        "counter.write_text(str(int(counter.read_text()) + 1) if counter.exists() else '1')\n"
        + ("pathlib.Path('docs/PRAXISMESH_PROJECT.md').write_text('# Synthetic project guide\\n')\n" if write_document else "")
        + "print(json.dumps({'type':'result','subtype':'success','is_error':False,'permission_denials':[],"
          "'result':'synthetic run completed','session_id':'onboarding-fixture'}),flush=True)\n",
        encoding="utf-8",
    )
    executable.chmod(0o700)
    registry = RuntimeRegistry()
    registry.register(GuideFixtureRuntime.name, lambda home: GuideFixtureRuntime(home, executable=str(executable)))
    with Platform(tmp_path / "state", runtime_registry=registry) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        prepared = platform.onboard_workspace(workspace.id, apply=True, agent_task=True)
        assert prepared["run"] is None
        result = platform.onboard_workspace(workspace.id, apply=True, runtime=GuideFixtureRuntime.name, timeout=10)
        assert result["run"].status == "succeeded"
        assert result["agent_document_present"] is write_document
        task_id = result["task"].id
        assert task_id == prepared["task"].id
        assert platform.tasks.get(task_id).status == "awaiting_acceptance"
        runs = platform.tasks.runs(task_id)
        assert len(runs) == 1 and runs[0].process_exit_code == 0
        platform.onboard_workspace(workspace.id, apply=True, runtime=GuideFixtureRuntime.name, timeout=10)
        assert len(platform.tasks.runs(task_id)) == 1
        assert counter.read_text() == "1"
        assert len(platform.tasks.list(workspace.id)) == 1
        assert any(event["kind"] == "run.succeeded" for event in platform.events(workspace.id, task_id=task_id))
