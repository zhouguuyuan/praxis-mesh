import json
from pathlib import Path
import sys
import threading
import time

import pytest

from praxismesh.cli import main
from praxismesh.runtime import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def sample(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text('[project]\nname="sample"\n')
    (project / "module.py").write_text('def hello():\n    return 1\n')
    return project, tmp_path / "data"


def test_cli_fresh_project_to_map_and_memory(sample, capsys):
    project, home = sample
    base = ["--data-home", str(home)]
    assert main(base + ["workspace", "attach", str(project), "--kind", "persistent"]) == 0
    workspace = json.loads(capsys.readouterr().out)
    assert main(base + ["task", "create", workspace["id"], "test", "--accept", "pass"]) == 0
    task = json.loads(capsys.readouterr().out)
    assert main(base + ["map", "scan", workspace["id"]]) == 0
    assert json.loads(capsys.readouterr().out)["schema"] == "agentos.project-map/1"
    assert main(base + ["memory", "write", workspace["id"], "本地知识", "--source", "tested"]) == 0
    capsys.readouterr()
    assert main(base + ["memory", "search", workspace["id"], "知识"]) == 0
    assert json.loads(capsys.readouterr().out)["records"]
    assert main(base + ["events", workspace["id"], "--task-id", task["id"]]) == 0
    assert json.loads(capsys.readouterr().out)[0]["kind"] == "task.created"
    assert sorted(p.name for p in project.iterdir()) == ["module.py", "pyproject.toml"]


def test_real_process_event_to_same_task_state(sample, tmp_path):
    project, home = sample
    executable = tmp_path / "fake-claude"
    executable.write_text('#!' + sys.executable + '\n' +
        'import json,sys,pathlib\n'
        'prompt=sys.stdin.read()\n'
        'pathlib.Path("delivered.txt").write_text("actual output")\n'
        'print(json.dumps({"type":"system","session_id":"fixture-session"}),flush=True)\n'
        'print(json.dumps({"type":"assistant","message":{"content":[{"type":"text","text":"done"}]}}),flush=True)\n'
        'print(json.dumps({"type":"result","subtype":"success","is_error":False,"permission_denials":[],"session_id":"fixture-session","result":"done","usage":{"input_tokens":3}}),flush=True)\n')
    executable.chmod(0o700)
    requests = []

    class RecordingRuntime(ClaudeCodeRuntime):
        def start(self, request):
            requests.append(request)
            return super().start(request)

    def factory(name, data, **options):
        return RecordingRuntime(data, executable=str(executable))

    with Platform(home, runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "write file", acceptance=["file exists"])
        result = platform.run(task.id, "claude-code", idempotency_key="run-once")
        assert result.status == "succeeded"
        assert platform.run(task.id, "claude-code", idempotency_key="run-once").id == result.id
        attempt = platform.store.connection.execute(
            "SELECT * FROM run_attempts WHERE run_id=?", (result.id,)).fetchone()
        assert attempt["status"] == "succeeded"
        assert attempt["command_id"] is not None
        request, = requests
        assert request.task_spec.goal == task.goal and request.task_spec.acceptance == task.acceptance
        assert request.grant_ref == attempt['grant_id'] and request.context_ref == result.id
        assert request.grant_ref not in request.prompt and 'data_only' in request.prompt
        observations = platform.execution.observe_attempt(attempt["id"])
        assert [item.cursor for item in observations] == list(range(1, len(observations) + 1))
        assert platform.store.connection.execute(
            "SELECT 1 FROM protocol_receipts WHERE attempt_id=?", (attempt["id"],)).fetchone()
        assert result.process_exit_code == 0
        assert result.session_id == "fixture-session"
        assert Path(result.result["stdout_path"]).is_file()
        assert (project / "delivered.txt").read_text() == "actual output"
        assert platform.tasks.get(task.id).status == "awaiting_acceptance"
        kinds = {e["kind"] for e in platform.events(workspace.id, task_id=task.id)}
        assert {"run.created", "run.started", "agent.message", "usage.updated", "run.succeeded"} <= kinds
        evidence = {"file exists": "delivered.txt actual output"}
        assert platform.complete_task(task.id, evidence, idempotency_key='attest-once').status == 'succeeded'
    with Platform(home) as fresh:
        assert fresh.complete_task(task.id, evidence, idempotency_key='attest-once').status == 'succeeded'
        rows = fresh.store.connection.execute('SELECT authority FROM protocol_attestations WHERE task_id=?', (task.id,))
        assert [row[0] for row in rows] == ['caller_attestation']
        assert fresh.tasks.get_run(result.id).result["receipt"]["usage"] == {"input_tokens": 3}


def test_unknown_exit_zero_not_task_success(sample, tmp_path):
    project, home = sample
    executable = tmp_path / "quiet"
    executable.write_text('#!' + sys.executable + '\nimport sys\nsys.stdin.read()\n')
    executable.chmod(0o700)
    with Platform(home, runtime_factory=lambda n, h: ClaudeCodeRuntime(h, executable=str(executable))) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "goal", acceptance=["pass"])
        result = platform.run(task.id, "claude-code")
        assert result.process_exit_code == 0
        assert result.status == platform.tasks.get(task.id).status == "unknown"


@pytest.mark.parametrize("first,status", [
    ('{"type":"error","error":{"code":"fatal"}}', "failed"),
    ('{"type":"result","permission_denials":["Write"]}', "blocked"),
    ('not-json-native-data', "unknown"),
])
def test_later_success_cannot_hide_fatal_or_missing_events(sample, tmp_path, first, status):
    project, home = sample
    executable = tmp_path / "event-order"
    executable.write_text('#!' + sys.executable + '\nimport sys,json\nsys.stdin.read()\n'
        + f'print({first!r})\n'
        + 'print(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"done"}))\n')
    executable.chmod(0o700)
    with Platform(home, runtime_factory=lambda n, h: ClaudeCodeRuntime(h, executable=str(executable))) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "goal", acceptance=["pass"])
        run = platform.run(task.id, "claude-code")
        assert run.status == status
        assert platform.tasks.get(task.id).status != "awaiting_acceptance"


def test_cross_task_resume_denied_before_launch(sample):
    project, home = sample
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        one = platform.tasks.create(workspace.id, "one", acceptance=["pass"])
        two = platform.tasks.create(workspace.id, "two", acceptance=["pass"])
        old = platform.tasks.create_run(one.id, "fixture")
        platform.tasks.finish_run(old.id, "unknown", {}, 0, "private-session")
        with pytest.raises(PermissionError):
            platform.run(two.id, "claude-code", session_id="private-session")
        assert platform.tasks.runs(two.id) == []


def test_same_task_resume_new_run(sample, tmp_path):
    project, home = sample
    executable = tmp_path / "resume"
    executable.write_text('#!' + sys.executable + '\nimport sys,json\nsys.stdin.read()\nprint(json.dumps({"type":"result","subtype":"success","is_error":False,"result":"resumed","session_id":"same-session"}))\n')
    executable.chmod(0o700)
    with Platform(home, runtime_factory=lambda n, h: ClaudeCodeRuntime(h, executable=str(executable))) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "resume", acceptance=["pass"])
        previous = platform.tasks.create_run(task.id, "claude-code")
        platform.tasks.finish_run(previous.id, "unknown", {}, 0, "same-session")
        result = platform.run(task.id, "claude-code", session_id="same-session")
        assert result.id != previous.id and result.status == "succeeded"


def test_resume_uses_attempt_status_not_compatibility_run_status(sample):
    project, home = sample
    from praxismesh.commands import request
    from praxismesh.core.protocol import RunAttempt

    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "resume consistency", acceptance=["pass"])
        grant = platform.execution.grant_execution(task.id, "fixture", session_id="same-session")
        old = platform.tasks.create_run(task.id, "fixture")
        attempt = RunAttempt(task.id, grant.grant_id, "fixture", status="running", run_id=old.id)
        with platform.store.transaction() as db:
            db.execute(
                "INSERT INTO run_attempts(id,task_id,grant_id,run_id,runtime,status,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (attempt.attempt_id, attempt.task_id, attempt.grant_id, attempt.run_id,
                 attempt.runtime, attempt.status, attempt.created_at, attempt.updated_at),
            )
            # 模拟兼容投影已终结但 Attempt 尚未终结；恢复必须以事实账本为准。
            db.execute("UPDATE runs SET status='succeeded',session_id='same-session' WHERE id=?", (old.id,))

        coordinator = platform.execution
        command = request("execution.resume", "resume-consistency", task_id=task.id,
                          grant_id=grant.grant_id, resume_from_attempt_id=attempt.attempt_id)
        with pytest.raises(PermissionError, match="恢复必须来自同一 Task"):
            coordinator.resume_attempt(command, attempt.attempt_id, grant)


def test_cross_request_cancel_only_live_handle(sample, tmp_path):
    project, home = sample
    executable = tmp_path / "wait"
    executable.write_text('#!' + sys.executable + '\nimport sys,time\nsys.stdin.read()\ntime.sleep(30)\n')
    executable.chmod(0o700)
    with Platform(home) as setup:
        workspace = setup.workspaces.attach(project)
        task = setup.tasks.create(workspace.id, "wait", acceptance=["pass"])
    result = []
    errors = []
    def worker():
        try:
            with Platform(home, runtime_factory=lambda n, h: ClaudeCodeRuntime(h, executable=str(executable))) as platform:
                result.append(platform.run(task.id, "claude-code"))
        except Exception as exc:
            errors.append(exc)
    thread = threading.Thread(target=worker)
    thread.start()
    deadline = time.monotonic() + 5
    with Platform(home) as client:
        while time.monotonic() < deadline:
            rows = client.tasks.runs(task.id)
            if rows and rows[0].status == "running":
                assert client.cancel(rows[0].id)
                break
            time.sleep(.01)
        else:
            pytest.fail("fixture process did not start")
    thread.join(5)
    assert not thread.is_alive() and not errors
    assert result[0].status == "cancelled"


def test_cli_errors_nonzero_and_json(sample, capsys):
    _, home = sample
    assert main(["--data-home", str(home), "workspace", "show", "missing"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["type"] == "ValueError"


def test_orphan_recovery_requires_explicit_owner_fact(sample):
    project, home = sample
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "lost host", acceptance=["pass"])
        run = platform.tasks.create_run(task.id, "fixture")
        platform.tasks.start_run(run.id)
        with pytest.raises(ValueError):
            platform.recover(run.id)
        recovered = platform.recover(run.id, owner_stopped=True)
        assert recovered.status == "unknown"
        assert recovered.result["native_cleanup"] == "unknown"
        assert not recovered.result["automatic_replay"]
        assert platform.tasks.create_run(task.id, "fixture").id != run.id


def test_cancelled_task_only_explicit_resume(sample):
    project, home = sample
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        task = platform.tasks.create(workspace.id, "cancel then resume", acceptance=["pass"])
        old = platform.tasks.create_run(task.id, "fixture")
        platform.tasks.finish_run(old.id, "cancelled", {}, -15, "session")
        with pytest.raises(ValueError):
            platform.tasks.create_run(task.id, "fixture")
        resumed = platform.tasks.create_run(task.id, "fixture", resume=True)
        assert resumed.status == "pending"


def test_map_incremental_same_store(sample):
    project, home = sample
    with Platform(home) as platform:
        workspace = platform.workspaces.attach(project)
        first = platform.scan(workspace.id)
        assert first["status"] == "complete"
        (project / "module.py").write_text('def changed():\n    return 2\n')
        second = platform.scan(workspace.id)
        assert "module.py" in second["incremental"]["changed"]
        assert platform.project_map(workspace.id) == second
