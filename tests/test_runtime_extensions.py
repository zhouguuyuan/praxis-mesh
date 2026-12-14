"""Extension adapters use synthetic CLIs, the official ACP echo Agent and temporary Git repositories only."""
from dataclasses import replace
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxismesh.runtime import ACPRuntime, OpenCodeRuntime, RuntimeRequest, runtime_for
from praxismesh.runtime.environments import (
    ContainerEnvironment, LocalEnvironment, SSHEnvironment, WorktreeEnvironment,
)
from praxismesh.runtime.process import ProcessRuntime


@pytest.fixture
def run_request(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return RuntimeRequest("extension_run", "Local synthetic task", project, timeout=8)


class FixtureRuntime(ProcessRuntime):
    name = "fixture-extension"

    def __init__(self, home, script, **options):
        super().__init__(home, executable=sys.executable, **options)
        self.script = str(script)

    def command(self, request):
        return [sys.executable, "-I", self.script]


def test_opencode_official_fields_and_no_fake_tool_start(tmp_path, run_request):
    runtime = OpenCodeRuntime(tmp_path)
    command = runtime.command(replace(run_request, session_id="ses_exact", model="provider/model"))
    assert command == ["opencode", "run", "--format", "json", "--session=ses_exact", "--model=provider/model"]
    assert "--auto" not in command and "--continue" not in command
    assert runtime.session({"sessionID":"ses_exact"}) == "ses_exact"
    assert runtime.normalize({"type":"tool_use","part":{"state":{"status":"completed"}}})[0].kind == "tool.finished"
    assert runtime.normalize({"type":"step_finish","part":{"reason":"tool-calls"}}) == []
    final = runtime.normalize({"type":"step_finish","part":{"reason":"stop","tokens":{"input":1}}})
    assert [event.kind for event in final] == ["usage.updated", "agent.turn_ended"]
    assert runtime.normalize({"type":"text","part":{"text":"answer"}})[0].payload == {"text":"answer"}
    assert runtime.normalize({"type":"error","error":{"name":"AuthError"}})[0].kind == "agent.error"
    assert runtime_for("opencode", tmp_path).name == "opencode"


def test_local_plan_preserves_argv_and_does_not_invoke_shell(tmp_path):
    argv = ["echo", "$(touch no)", "a b"]
    plan = LocalEnvironment().prepare(argv, tmp_path)
    assert plan.argv == argv and plan.cwd == tmp_path
    assert plan.close()["cleanup"]["status"] == "not_needed"
    assert plan.close() == plan.metadata
    assert not (tmp_path / "no").exists()


@pytest.fixture
def git_project(tmp_path):
    root = tmp_path / "git-project"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    (root / "source.txt").write_text("committed source")
    (root / ".gitignore").write_text("ignored/\n")
    (root / "module").mkdir()
    (root / "module" / "source.txt").write_text("module")
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    # Commit only this test’s temporary fixture, never user projects.
    subprocess.run(["git", "-C", str(root), "-c", "user.name=Fixture", "-c",
                    "user.email=fixture@example.invalid", "commit", "-qm", "fixture"], check=True)
    return root


def test_worktree_actual_isolation_and_artifact_preservation(tmp_path, git_project):
    (git_project / "source.txt").write_text("uncommitted source stays here")
    env = WorktreeEnvironment(tmp_path / "worktrees", remove_clean=True)
    plan = env.prepare([sys.executable, "-c", "pass"], git_project)
    assert (plan.cwd / "source.txt").read_text() == "committed source"
    (plan.cwd / "artifact.txt").write_text("undelivered output")
    assert plan.close()["cleanup"]["status"] == "retained"
    assert (plan.cwd / "artifact.txt").read_text() == "undelivered output"
    assert (git_project / "source.txt").read_text() == "uncommitted source stays here"
    assert not (git_project / "artifact.txt").exists()


def test_worktree_clean_removal_and_ignored_file_retention(tmp_path, git_project):
    env = WorktreeEnvironment(tmp_path / "worktrees", remove_clean=True)
    clean = env.prepare(["echo", "x"], git_project / "module")
    assert clean.cwd.name == "module"
    clean_root = Path(clean.metadata["root"])
    assert clean.close()["cleanup"]["status"] == "removed_clean_worktree"
    assert not clean_root.exists()
    ignored = env.prepare(["echo", "x"], git_project)
    (ignored.cwd / "ignored").mkdir()
    (ignored.cwd / "ignored" / "output.txt").write_text("keep me")
    assert ignored.close()["cleanup"]["status"] == "retained"
    assert (ignored.cwd / "ignored" / "output.txt").exists()


def test_worktree_consumed_by_runtime_not_just_planned(tmp_path, git_project):
    script = tmp_path / "synthetic-agent.py"
    script.write_text('from pathlib import Path\nPath("result.txt").write_text("done")\nprint("{}")\n')
    with FixtureRuntime(tmp_path / "state", script, environment=WorktreeEnvironment(tmp_path / "isolated")) as runtime:
        request = RuntimeRequest("worktree_run", "fixture", git_project)
        runtime.start(request)
        result = runtime.wait(request.run_id, 5)
    assert result.process_exit_code == 0 and result.error is None
    assert result.environment["kind"] == "worktree"
    assert (Path(result.environment["root"]) / "result.txt").read_text() == "done"
    assert not (git_project / "result.txt").exists()
    assert result.environment["cleanup"]["status"] == "retained"


def test_worktree_cannot_be_created_inside_source(tmp_path, git_project):
    with pytest.raises(ValueError, match="outside the source repository"):
        WorktreeEnvironment(git_project / "bad").prepare(["echo", "x"], git_project)
    assert not (git_project / "bad").exists()


def test_ssh_remote_shell_quotes_every_argument_without_connecting(tmp_path):
    remote = tmp_path / "repo'; touch BAD; echo '"
    remote.mkdir()
    argument = "hello'; touch BAD; echo '"
    env = SSHEnvironment("user@known-host", str(remote))
    plan = env.prepare([sys.executable, "-I", "-c", "import sys,json; print(json.dumps(sys.argv[1:]))", argument], tmp_path)
    assert "BatchMode=yes" in plan.argv and "StrictHostKeyChecking=yes" in plan.argv
    assert plan.argv[-2] == "user@known-host"
    # Execute the quoted command locally only, never connect to a remote host.
    echoed = subprocess.run(["sh", "-c", plan.argv[-1]], cwd=tmp_path, text=True, capture_output=True, check=True)
    assert json.loads(echoed.stdout) == [argument]
    assert not (tmp_path / "BAD").exists() and not (remote / "BAD").exists()
    assert plan.close()["cleanup"]["status"] == "remote_unknown"
    with pytest.raises(NotImplementedError, match="read-only"):
        env.prepare(["echo", "x"], tmp_path, "read-only")


@pytest.mark.parametrize("target,path", [("-oProxyCommand=bad","/tmp"), ("host;bad","/tmp"),
                                         ("host","relative"), ("host","/tmp\nBAD")])
def test_invalid_ssh_parameters_rejected(target, path):
    with pytest.raises(ValueError):
        SSHEnvironment(target, path)


def test_container_is_offline_unprivileged_and_owned_cleanup(tmp_path, monkeypatch):
    plan = ContainerEnvironment("local/fixture:1").prepare(["echo", "a b"], tmp_path, "read-only")
    assert "--pull=never" in plan.argv and "--network=none" in plan.argv
    assert "--host=unix:///var/run/docker.sock" in plan.argv
    assert "--cap-drop=ALL" in plan.argv and "--security-opt=no-new-privileges" in plan.argv
    assert "--read-only" in plan.argv and "--privileged" not in plan.argv
    # A host client using a local socket does not mount that socket inside a container.
    mount = plan.argv[plan.argv.index("--mount") + 1]
    assert "docker.sock" not in mount
    assert mount.endswith(",readonly")
    assert plan.argv[-3:] == ["echo", "local/fixture:1", "a b"]
    label = plan.argv[plan.argv.index("--label") + 1].split("=", 1)[1]
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        output = json.dumps({"praxismesh.run-owner": label}) if "inspect" in argv else "removed"
        return subprocess.CompletedProcess(argv, 0, output, "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    plan.started = True
    assert plan.close()["cleanup"]["status"] == "removed_owned_container"
    assert len(calls) == 2 and "inspect" in calls[0] and "rm" in calls[1]
    assert plan.close()["cleanup"]["status"] == "removed_owned_container"
    assert len(calls) == 2


def test_container_cleanup_will_not_delete_wrong_owner(tmp_path, monkeypatch):
    plan = ContainerEnvironment("fixture:1").prepare(["echo"], tmp_path)
    plan.started = True
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, "{}", "")

    monkeypatch.setattr(subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="ownership labels"):
        plan.close()
    assert len(calls) == 1 and "rm" not in calls[0]


@pytest.fixture(scope="module")
def sdk_python():
    configured = os.environ.get("ACP_TEST_PYTHON")
    if configured:
        subprocess.run([configured, "-I", "-c", "import acp"], check=True)
        return configured
    if importlib.util.find_spec("acp"):
        return sys.executable
    pytest.skip("ACP SDK absent; ACP_TEST_PYTHON may select a separate interpreter with the official SDK installed")


@pytest.fixture
def acp_agent(tmp_path):
    script = tmp_path / "echo-acp.py"
    script.write_text('''
import asyncio, sys
from pathlib import Path
from acp import Agent, run_agent, InitializeResponse, NewSessionResponse, PromptResponse
from acp.schema import AgentCapabilities, AgentMessageChunk, TextContentBlock, LoadSessionResponse, PermissionOption, ToolCallUpdate
class Echo(Agent):
    def __init__(self): self.stopped = asyncio.Event()
    def on_connect(self, conn): self.conn = conn
    async def initialize(self, protocol_version, **kwargs):
        return InitializeResponse(protocol_version=protocol_version, agent_capabilities=AgentCapabilities(load_session="--no-load" not in sys.argv))
    async def new_session(self, cwd, **kwargs):
        self.cwd = cwd
        return NewSessionResponse(session_id="synthetic-session")
    async def load_session(self, cwd, session_id, **kwargs):
        self.cwd = cwd
        return LoadSessionResponse()
    async def cancel(self, session_id, **kwargs):
        Path(self.cwd, "cancel.marker").write_text("session/cancel received")
        self.stopped.set()
    async def prompt(self, session_id, prompt, **kwargs):
        if "--permission" in sys.argv:
            response = await self.conn.request_permission(session_id=session_id,
                tool_call=ToolCallUpdate(tool_call_id="synthetic-tool",title="Synthetic permission"),
                options=[PermissionOption(option_id="once",name="Allow once",kind="allow_once")])
            text = response.outcome.outcome
        else:
            text = "|".join(block.text for block in prompt)
        await self.conn.session_update(session_id=session_id,update=AgentMessageChunk(content=TextContentBlock(text=text)))
        if "--slow" in sys.argv:
            await self.stopped.wait()
            return PromptResponse(stop_reason="cancelled")
        return PromptResponse(stop_reason="end_turn")
asyncio.run(run_agent(Echo()))
''', encoding="utf-8")
    return script


def make_acp(tmp_path, sdk_python, acp_agent, *flags):
    return ACPRuntime(tmp_path / "state", python_executable=sdk_python,
                      agent_command=[sdk_python, "-I", str(acp_agent), *flags])


def test_official_acp_sdk_roundtrip_and_resume(tmp_path, sdk_python, acp_agent, run_request):
    with make_acp(tmp_path, sdk_python, acp_agent) as runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        result = runtime.wait(run_request.run_id, 5)
        assert result.process_exit_code == 0 and result.session_id == "synthetic-session"
        assert any(event.kind == "agent.message" and event.payload["text"] == run_request.prompt for event in events)
        assert any(event.kind == "agent.turn_ended" and event.payload["response"]["stopReason"] == "end_turn" for event in events)
        initialized = next(event.payload for event in events if event.kind == "runtime.native_event" and event.payload["type"] == "acp.initialized")
        assert initialized["response"]["agentCapabilities"]["loadSession"]
        resumed = replace(run_request, run_id="resume_acp", session_id=result.session_id)
        runtime.resume(resumed)
        assert runtime.wait(resumed.run_id, 5).process_exit_code == 0


def test_acp_permission_is_denied_without_replay(tmp_path, sdk_python, acp_agent, run_request):
    with make_acp(tmp_path, sdk_python, acp_agent, "--permission") as runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        result = runtime.wait(run_request.run_id)
    assert result.process_exit_code == 0
    assert sum(event.kind == "permission.denied" for event in events) == 1
    assert any(event.kind == "agent.message" and event.payload["text"] == "cancelled" for event in events)
    assert len(list((tmp_path / "state" / "runs").iterdir())) == 1


def test_acp_protocol_cancel_and_process_cleanup(tmp_path, sdk_python, acp_agent, run_request):
    with make_acp(tmp_path, sdk_python, acp_agent, "--slow") as runtime:
        runtime.start(run_request)
        for event in runtime.events(run_request.run_id):
            if event.kind == "agent.message":
                assert runtime.cancel(run_request.run_id)
                break
        result = runtime.wait(run_request.run_id, 5)
    assert result.cancelled and not result.timed_out
    assert (Path(run_request.cwd) / "cancel.marker").read_text() == "session/cancel received"
    records = [json.loads(line) for line in Path(result.stdout_path).read_text().splitlines()]
    assert any(row["type"] == "acp.cancel_requested" for row in records)
    assert any(row["type"] == "acp.prompt_finished" and row["response"]["stopReason"] == "cancelled" for row in records)


def test_acp_negotiated_unsupported_resume(tmp_path, sdk_python, acp_agent, run_request):
    with make_acp(tmp_path, sdk_python, acp_agent, "--no-load") as runtime:
        resumed = replace(run_request, session_id="old-session")
        runtime.resume(resumed)
        events = list(runtime.events(resumed.run_id))
        result = runtime.wait(resumed.run_id, 5)
    assert result.process_exit_code == 2
    assert any(event.kind == "agent.error" and event.payload["code"] == "unsupported_resume" for event in events)
    assert not any(event.kind == "agent.message" for event in events)


def test_acp_model_selection_is_negotiated_without_permission_changes(tmp_path, sdk_python, acp_agent, run_request):
    runtime = make_acp(tmp_path, sdk_python, acp_agent)
    command = runtime.command(replace(run_request, model="some-model"))
    assert "--model=some-model" in command
    assert runtime.capabilities()["model_selection"] == "negotiated"
    assert runtime.capabilities()["permission_requests"] == "deny-only"
    assert not runtime.capabilities()["send"]
    with pytest.raises(NotImplementedError, match="supports Local"):
        ACPRuntime(tmp_path, environment=ContainerEnvironment("fixture:1"))
