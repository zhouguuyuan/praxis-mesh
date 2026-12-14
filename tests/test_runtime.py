"""Synthetic CLI processes only; no real models or native permission bypass."""
from dataclasses import replace
from pathlib import Path
import signal
import stat
import sys
import time

import pytest

from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.runtime.codex import CodexRuntime
from praxismesh.runtime.process import RuntimeRequest


class FixtureRuntime(ClaudeCodeRuntime):
    name = "fixture"

    def __init__(self, home, script):
        super().__init__(home, executable=sys.executable)
        self.script = str(script)

    def command(self, run_request):
        return [sys.executable, "-I", self.script]


@pytest.fixture
def run_request(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    return RuntimeRequest("run_fixture", "Unicode input 中文\nSecond line", project, timeout=5)


def fixture_runtime(tmp_path, code):
    script = tmp_path / "fixture_cli.py"
    script.write_text(code, encoding="utf-8")
    return FixtureRuntime(tmp_path / "state", script)


def test_native_stream_retains_process_facts_not_task_success(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import json, pathlib, sys
prompt = sys.stdin.read()
pathlib.Path("artifact.txt").write_text(prompt)
print(json.dumps({"type":"system","subtype":"init","session_id":"native-session"}), flush=True)
print(json.dumps({"type":"assistant","message":{"content":[{"type":"tool_use","id":"t1","name":"Write","input":{"path":"artifact.txt"}}]}}), flush=True)
print(json.dumps({"type":"user","message":{"content":[{"type":"tool_result","tool_use_id":"t1","is_error":False}]}}), flush=True)
print(json.dumps({"type":"assistant","message":{"content":[{"type":"text","text":"Written"}]}}), flush=True)
print(json.dumps({"type":"result","subtype":"success","is_error":False,"usage":{"input_tokens":5}}), flush=True)
print("stderr retained", file=sys.stderr)
''')
    with runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        result = runtime.wait(run_request.run_id, 5)
    assert result.process_exit_code == 0
    assert result.session_id == "native-session"
    assert result.error is None
    assert (Path(run_request.cwd) / "artifact.txt").read_text() == run_request.prompt
    kinds = [event.kind for event in events]
    assert "tool.started" in kinds and "tool.finished" in kinds
    assert "agent.turn_ended" in kinds and "usage.updated" in kinds
    assert not any("succeeded" in event.kind for event in events)
    assert "status" not in result.to_dict()
    assert "stderr retained" in Path(result.stderr_path).read_text()
    assert len(Path(result.stdout_path).read_text().splitlines()) == 5
    assert stat.S_IMODE(Path(result.events_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(result.events_path).parent.stat().st_mode) == 0o700
    assert events[-1].kind == "runtime.process_exited"


def test_nonzero_and_permission_denial_remain_unmodified(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import json,sys
print(json.dumps({"type":"result","subtype":"error_during_execution","is_error":True,"permission_denials":[{"tool_name":"Write"}]}))
print("Actual permission error", file=sys.stderr)
sys.exit(1)
''')
    with runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        result = runtime.wait(run_request.run_id)
    assert result.process_exit_code == 1
    record = next(event.payload for event in events if event.kind == "agent.turn_ended")
    assert record["permission_denials"] == [{"tool_name": "Write"}]
    assert "Actual permission error" in Path(result.stderr_path).read_text()
    assert len([event for event in events if event.kind == "runtime.process_started"]) == 1


def test_cancel_process_group_and_no_replay(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import json, pathlib, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(30)"])
pathlib.Path("child.pid").write_text(str(child.pid))
print(json.dumps({"type":"system","session_id":"cancel-session"}), flush=True)
time.sleep(30)
''')
    with runtime:
        handle = runtime.start(run_request)
        for event in runtime.events(run_request.run_id):
            if event.kind == "runtime.native_event":
                assert runtime.cancel(run_request.run_id)
                break
        result = runtime.wait(run_request.run_id, 5)
        assert handle.process.poll() is not None
    assert result.cancelled and not result.timed_out
    assert result.process_exit_code in (-signal.SIGTERM, -signal.SIGKILL)
    child = int((Path(run_request.cwd) / "child.pid").read_text())
    stat_path = Path(f"/proc/{child}/stat")
    # The system may not have reaped zombies yet; they no longer execute or own running resources.
    assert not stat_path.exists() or stat_path.read_text().split(") ", 1)[1].startswith("Z ")


def test_timeout_and_cancel_are_different(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, "import time; time.sleep(30)")
    run_request = replace(run_request, timeout=0.15)
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
    assert result.timed_out and not result.cancelled
    assert result.process_exit_code < 0


def test_closed_stdout_does_not_bypass_timeout(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, "import os,time; os.close(1); time.sleep(30)")
    run_request = replace(run_request, timeout=0.15)
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
    assert result.timed_out


def test_descendant_stdout_cannot_hold_finished_cli_forever(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import subprocess,sys
subprocess.Popen([sys.executable,"-I","-c","import time; time.sleep(30)"])
''')
    started = time.monotonic()
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
    assert result.process_exit_code == 0
    assert not result.timed_out
    assert time.monotonic() - started < 4


def test_invalid_json_and_oversized_line_do_not_fake_native_event(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
print("not json")
print("x" * (1024 * 1024 + 1))
print('{"type":"result","is_error":false}')
''')
    with runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        result = runtime.wait(run_request.run_id)
    native = [event for event in events if event.kind == "runtime.native_event"]
    assert len(native) == 1 and native[0].payload["type"] == "result"
    assert len([event for event in events if event.kind == "runtime.protocol_warning"]) == 2
    assert Path(result.stdout_path).stat().st_size > 1024 * 1024


def test_output_budget_stops_unbounded_stream(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import os
while True: os.write(1,b"x"*65536)
''')
    run_request = replace(run_request, max_stdout_bytes=1024 * 1024)
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
    assert result.error == "stdout_limit_exceeded"
    assert Path(result.stdout_path).stat().st_size == run_request.max_stdout_bytes


def test_stderr_budget_stops_unbounded_error_stream(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import os
while True: os.write(2,b"x"*65536)
''')
    run_request = replace(run_request, max_stderr_bytes=131072)
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
    assert result.error == "stderr_limit_exceeded"
    assert Path(result.stderr_path).stat().st_size == run_request.max_stderr_bytes


def test_slow_consumer_replays_disk_without_memory_queue(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import json
for i in range(2000): print(json.dumps({"type":"counter","i":i}))
''')
    with runtime:
        runtime.start(run_request)
        result = runtime.wait(run_request.run_id, 5)
        # Waiting before consuming must neither deadlock nor lose events.
        events = list(runtime.events(run_request.run_id))
    assert result.process_exit_code == 0
    native = [event.payload["i"] for event in events if event.kind == "runtime.native_event"]
    assert native == list(range(2000))


def test_safe_native_commands_and_capabilities(tmp_path, run_request):
    claude = ClaudeCodeRuntime(tmp_path)
    codex = CodexRuntime(tmp_path)
    assert claude.command(run_request) == ["claude", "--print", "--verbose", "--output-format", "stream-json"]
    resumed = replace(run_request, session_id="explicit-session", model="user-selected-model")
    assert "--resume=explicit-session" in claude.command(resumed)
    assert claude.command(resumed)[-1] == "--model=user-selected-model"
    assert codex.command(replace(resumed, access="read-only")) == [
        "codex", "--sandbox", "read-only", "exec", "resume", "--json",
        "--model", "user-selected-model", "explicit-session", "-",
    ]
    assert not claude.capabilities()["read_only"]
    assert codex.capabilities()["read_only"]
    assert not claude.capabilities()["send"]
    for command in (claude.command(run_request), codex.command(run_request)):
        assert not any("bypass" in word or "danger" in word or "yolo" in word for word in command)


@pytest.mark.parametrize("mutation", [
    {"run_id":"../../escape"}, {"prompt":"  "}, {"timeout":-1},
    {"timeout":float("nan")}, {"access":"admin"}, {"max_stdout_bytes":10},
    {"access":"read-only"}, {"session_id":"--dangerously-skip-permissions"},
    {"session_id":"-"}, {"session_id":"valid\n--option"},
    {"model":"--dangerously-skip-permissions"}, {"model":"bad\x00model"},
    {"model":""}, {"max_stderr_bytes":0},
])
def test_invalid_run_request_does_not_launch(tmp_path, run_request, mutation):
    runtime = fixture_runtime(tmp_path, "raise AssertionError('must not launch')")
    with pytest.raises(ValueError):
        runtime.start(replace(run_request, **mutation))
    assert not runtime.home.exists()


def test_missing_runtime_and_explicit_resume(tmp_path, run_request):
    runtime = ClaudeCodeRuntime(tmp_path / "state", executable="praxismesh-does-not-exist")
    assert not runtime.capabilities()["installed"]
    with pytest.raises(FileNotFoundError):
        runtime.start(run_request)
    with pytest.raises(ValueError, match="session_id"):
        runtime.resume(run_request)
    assert not runtime.home.exists()


def test_duplicate_run_and_send_never_replay(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, "pass")
    with runtime:
        runtime.start(run_request)
        runtime.wait(run_request.run_id, 5)
        assert not runtime.cancel(run_request.run_id)
        with pytest.raises(ValueError, match="already started"):
            runtime.start(run_request)
        with pytest.raises(NotImplementedError):
            runtime.send(run_request.run_id, "Do not automatically replay")


def test_codex_events_preserve_unknown_usage(tmp_path):
    runtime = CodexRuntime(tmp_path)
    assert runtime.session({"type":"thread.started","thread_id":"thread-1"}) == "thread-1"
    assert runtime.session({"type":"turn.completed","thread_id":"thread-1"}) is None
    assert runtime.normalize({"type":"turn.completed"})[0].kind == "agent.turn_ended"
    assert not any(event.kind == "usage.updated" for event in runtime.normalize({"type":"turn.completed"}))
    assert runtime.normalize({"type":"item.completed","item":{"type":"agent_message","text":"answer"}})[0].payload == {"text":"answer"}
    assert runtime.normalize({"type":"item.started","item":None}) == []


def test_raw_json_nonobject_and_no_newline(tmp_path, run_request):
    runtime = fixture_runtime(tmp_path, '''
import sys
print("[]")
sys.stdout.write('{"type":"result"}')
''')
    with runtime:
        runtime.start(run_request)
        events = list(runtime.events(run_request.run_id))
        runtime.wait(run_request.run_id)
    assert any(event.kind == "runtime.protocol_warning" for event in events)
    assert sum(event.kind == "agent.turn_ended" for event in events) == 1
