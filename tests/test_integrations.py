import json
from pathlib import Path
import sys

import pytest

from praxismesh.integrations import SeatMuxRuntime
from praxismesh.runtime import RuntimeRequest, runtime_for
from praxismesh.sdk import Platform


@pytest.fixture
def environment(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    config = tmp_path / "providers.yaml"
    config.write_text("# fixture; not a production configuration\n")
    executable = tmp_path / "resource-wrapper"
    executable.write_text('#!' + sys.executable + '\n' +
        'import sys,json,pathlib\n'
        'text=sys.stdin.read()\n'
        'pathlib.Path("actual-argv.json").write_text(json.dumps(sys.argv[1:]))\n'
        'pathlib.Path("actual-prompt.txt").write_text(text)\n'
        'print(json.dumps({"status":"success","protocol":"acp","auth_method":"oauth-personal","stop_reason":"end_turn","process_cleanup":"terminated","native_exit_code":-15,"response":"fixture result","usage":{"input_tokens":9},"served_model":None,"target_id":"external-owned"}))\n')
    executable.chmod(0o700)
    return project, config, executable


def test_seatmux_command_real_sdk_state(environment, tmp_path):
    project, _, executable = environment
    factory = lambda name, home, **options: SeatMuxRuntime(home, agent="agy", executable=str(executable))
    with Platform(tmp_path / "data", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "fixture", acceptance=["pass"])
        run = platform.run(task.id, "seatmux", model="explicit-model")
        assert run.status == "succeeded"
        assert run.result["receipt"]["native_exit_code"] == -15
        assert run.result["receipt"]["served_model"] is None
        assert platform.tasks.get(task.id).status == "awaiting_acceptance"
        argv = json.loads((project / "actual-argv.json").read_text())
        assert argv[:5] == ["run", "--agent", "agy", "--account", "auto"]
        assert "--allow-tool" not in argv


@pytest.mark.parametrize("agent", ["antigravity", "agy", "claude", "cc", "claude-code", "codex"])
def test_seatmux_public_agent_names_and_aliases(environment, tmp_path, agent):
    project, _, executable = environment
    account = "auto" if agent in {"antigravity", "agy"} else "fixture-account"
    with SeatMuxRuntime(tmp_path / "data", agent=agent, account=account, executable=str(executable)) as runtime:
        argv = runtime.command(RuntimeRequest("contract", "fixture", project, model="explicit-model"))
    assert argv[:6] == [str(executable), "run", "--agent", agent, "--account", account]
    assert "--allow-tool" not in argv
    assert not (project / "actual-argv.json").exists()


@pytest.mark.parametrize("agent", ["antigravity", "agy", "claude", "cc", "claude-code", "codex"])
def test_seatmux_missing_public_contract_inputs_do_not_start(environment, tmp_path, agent):
    project, _, executable = environment
    with SeatMuxRuntime(tmp_path / "data", agent=agent, executable=str(executable)) as runtime:
        with pytest.raises(ValueError, match="explicit model|explicit host-provided account"):
            runtime.start(RuntimeRequest("missing_input", "fixture", project))
        assert not runtime._runs
    assert not (project / "actual-argv.json").exists()
    assert not (tmp_path / "data" / "runs").exists()


def test_seatmux_canonical_agent_consumes_organization_context(environment, tmp_path):
    project, _, executable = environment
    factory = lambda name, home, **options: SeatMuxRuntime(home, agent="antigravity", executable=str(executable))
    with Platform(tmp_path / "data", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.create_task(workspace.id, "Work through external native services", acceptance=["Inspect actual deliverables"])
        role = platform.organization.get_role(task.owner_role_id)
        platform.organization.remember(role.organization_id, "role", role.id,
                                       "Native tasks must not be replayed after permission denial", "fixture", kind="constraint")
        run = platform.run(task.id, "seatmux", model="explicit-model")
        assert run.status == "succeeded"
        assert run.result["receipt"]["served_model"] is None
        assert run.result["receipt"]["protocol"] == "acp"
        assert platform.tasks.get(task.id).owner_role_id == role.id
        assert platform.tasks.get(task.id).status == "awaiting_acceptance"
        executions = platform.organization.executions(task_id=task.id)
        assert len(executions) == 1
        execution = executions[0]
        assert execution.run_id == run.id and execution.cleanup == "confirmed"
        assert platform.organization.get_agent(execution.agent_id).lifecycle == "closed"
        assert "Native tasks must not be replayed after permission denial" in (project / "actual-prompt.txt").read_text()
        argv = json.loads((project / "actual-argv.json").read_text())
        assert argv[argv.index("--agent") + 1] == "antigravity"
        assert "--allow-tool" not in argv


def test_runtime_registration_lazy(environment, tmp_path):
    with pytest.raises(ValueError, match="not registered"):
        runtime_for("llm-gateway", tmp_path / "data")
    assert isinstance(runtime_for("seatmux", tmp_path / "data", agent="cc"), SeatMuxRuntime)


def test_unsupported_resume_read_only_no_start(environment, tmp_path):
    project, _, executable = environment
    with SeatMuxRuntime(tmp_path / "data", agent="cc", executable=str(executable)) as runtime:
        with pytest.raises(ValueError, match="read-only"):
            runtime.start(RuntimeRequest("read_only", "fixture", project, access="read-only"))
        with pytest.raises(NotImplementedError):
            runtime.start(RuntimeRequest("resume", "fixture", project, session_id="session"))
    assert not (project / "actual-argv.json").exists()


@pytest.mark.parametrize("account", ["--allow-tool", "auto\npermission", ""])
def test_no_account_option_injection(tmp_path, account):
    with pytest.raises(ValueError):
        SeatMuxRuntime(tmp_path / "data", agent="agy", account=account)
