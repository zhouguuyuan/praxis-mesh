import json
from pathlib import Path
import sys

import pytest

from agentos.integrations import GatewayRuntime, SeatMuxRuntime
from agentos.runtime import RuntimeRequest, runtime_for
from agentos.sdk import Platform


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
        'print(json.dumps({"status":"success","protocol":"acp","auth_method":"oauth-personal","stop_reason":"end_turn","process_cleanup":"terminated","native_exit_code":-15,"response":"fixture result","usage":{"input_tokens":9},"served_model":None,"target_id":"external-owned"}))\n')
    executable.chmod(0o700)
    return project, config, executable


def test_gateway_public_command_no_pool_or_permission_override(environment, tmp_path):
    project, config, executable = environment
    runtime = GatewayRuntime(tmp_path / "data", config=config, executable=str(executable))
    request = RuntimeRequest("run_test", "private prompt", project)
    argv = runtime.command(request)
    assert argv[1:4] == ["sub", "--config", str(config)]
    assert "--model" not in argv
    assert "private prompt" not in argv
    assert not any("permission" in value or "allow-tool" in value for value in argv)
    with runtime:
        runtime.start(request)
        events = list(runtime.events(request.run_id))
        result = runtime.wait(request.run_id)
    assert result.process_exit_code == 0
    assert next(e for e in events if e.kind == "agent.turn_ended").payload["target_id"] == "external-owned"
    assert runtime.capabilities()["automatic_replay"] is False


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


def test_gateway_sdk_preserves_canonical_selection(environment, tmp_path):
    project, config, executable = environment
    factory = lambda name, home, **options: GatewayRuntime(home, config=config, executable=str(executable))
    with Platform(tmp_path / "data", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "fixture", acceptance=["pass"])
        run = platform.run(task.id, "llm-gateway")
        assert run.status == "succeeded"
        argv = json.loads((project / "actual-argv.json").read_text())
        assert "--model" not in argv
        assert run.result["receipt"]["usage"] == {"input_tokens": 9}


def test_runtime_registration_lazy(environment, tmp_path):
    _, config, _ = environment
    assert isinstance(runtime_for("llm-gateway", tmp_path / "data", config=config), GatewayRuntime)
    assert isinstance(runtime_for("seatmux", tmp_path / "data", agent="cc"), SeatMuxRuntime)


@pytest.mark.parametrize("url", ["https://remote.example", "http://127.0.0.1@remote.example", "http://user:pass@localhost", "http://localhost/path", "http://localhost?key=secret"])
def test_gateway_only_explicit_local_endpoint(environment, tmp_path, url):
    _, config, _ = environment
    with pytest.raises(ValueError):
        GatewayRuntime(tmp_path / "data", config=config, gateway_url=url)


def test_unsupported_resume_read_only_no_start(environment, tmp_path):
    project, _, executable = environment
    with SeatMuxRuntime(tmp_path / "data", agent="cc", executable=str(executable)) as runtime:
        with pytest.raises(ValueError, match="只读"):
            runtime.start(RuntimeRequest("read_only", "fixture", project, access="read-only"))
        with pytest.raises(NotImplementedError):
            runtime.start(RuntimeRequest("resume", "fixture", project, session_id="session"))
    assert not (project / "actual-argv.json").exists()


@pytest.mark.parametrize("account", ["--allow-tool", "auto\npermission", ""])
def test_no_account_option_injection(tmp_path, account):
    with pytest.raises(ValueError):
        SeatMuxRuntime(tmp_path / "data", agent="agy", account=account)
