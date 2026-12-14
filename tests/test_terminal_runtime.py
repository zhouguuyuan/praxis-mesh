"""Real local synthetic PTY programs without models or production native services."""
import base64
from dataclasses import replace
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import time

import pytest

from praxismesh.runtime.process import RuntimeRequest
from praxismesh.runtime.terminal import MAX_TERMINAL_CHUNK, TerminalRuntime
from praxismesh.runtime.environments import ContainerEnvironment, WorktreeEnvironment

pytestmark = pytest.mark.skipif(os.name != "posix", reason="PTY requires POSIX")


@pytest.fixture
def terminal_program(tmp_path):
    script = tmp_path / "synthetic_terminal.py"
    script.write_text('''
import fcntl,json,os,struct,subprocess,sys,termios,time,tty
from pathlib import Path
tty.setraw(0)
with open("/dev/tty", "rb", buffering=0) as control:
    assert os.isatty(control.fileno())
ready = {"isatty": [os.isatty(fd) for fd in (0,1,2)], "goal": sys.argv[-1], "cwd": os.getcwd()}
os.write(1,b"READY " + json.dumps(ready).encode() + b"\\n")
os.write(2,b"STDERR \\xff\\x00\\x1b[31m\\n")
while True:
    command = sys.stdin.buffer.readline()
    if command == b"finish\\n":
        os.write(1,b'{"type":"result","subtype":"success","is_error":false}\\n')
        break
    if command == b"size\\n":
        rows,cols,_,_ = struct.unpack("HHHH",fcntl.ioctl(0,termios.TIOCGWINSZ,b"\\0"*8))
        os.write(1,f"SIZE {rows} {cols}\\n".encode())
    elif command == b"child\\n":
        child = subprocess.Popen([sys.executable,"-I","-c","import time;time.sleep(60)"])
        Path("child.pid").write_text(str(child.pid))
        os.write(1,b"CHILD STARTED\\n")
    elif command == b"flood\\n":
        while True: os.write(1,b"x"*65536)
    elif command == b"pause\\n":
        os.write(1,b"PAUSED\\n")
        time.sleep(60)
    else:
        os.write(1,b"ECHO " + command)
''', encoding="utf-8")
    return script


@pytest.fixture
def terminal_scope(tmp_path, terminal_program):
    source = tmp_path / "workspace"
    source.mkdir()
    request = RuntimeRequest("terminal_test", "selected terminal goal", source, timeout=6)
    runtime = TerminalRuntime(tmp_path / "state", native_runtime="custom", executable=sys.executable,
                              arguments=["-I", str(terminal_program)])
    with runtime:
        runtime.start(request)
        wait_for_output(runtime, request.run_id, b"READY ")
        yield runtime, request


def all_output(runtime, run_id):
    offset = 0
    chunks = []
    while True:
        page = runtime.read(run_id, offset=offset)
        data = base64.b64decode(page["data"], validate=True)
        chunks.append(data)
        assert page["next_offset"] == offset + len(data)
        offset = page["next_offset"]
        if not data:
            return b"".join(chunks)


def wait_for_output(runtime, run_id, expected, timeout=4):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        output = all_output(runtime, run_id)
        if expected in output:
            return output
        time.sleep(0.01)
    raise AssertionError(f"Not observed {expected!r}; actual output {output[-1024:]!r}")


def finish(runtime, request):
    assert runtime.send(request.run_id, "finish\n") == 7
    result = runtime.wait(request.run_id, 5)
    assert result.process_exit_code == 0 and result.error is None
    return result


def test_real_pty_controlling_terminal_input_bytes_and_disk_replay(terminal_scope):
    runtime, request = terminal_scope
    ready = json.loads(wait_for_output(runtime, request.run_id, b"STDERR ").split(b"READY ", 1)[1].split(b"\n", 1)[0])
    assert ready == {"isatty":[True, True, True], "goal":request.prompt, "cwd":str(request.cwd)}
    message = "Unicode PTY 中文\n".encode()
    assert runtime.send(request.run_id, message) == len(message)
    output = wait_for_output(runtime, request.run_id, b"ECHO " + message)
    assert b"STDERR \xff\x00\x1b[31m" in output
    result = finish(runtime, request)
    events = list(runtime.events(request.run_id))
    streamed = b"".join(base64.b64decode(event.payload["data"]) for event in events if event.kind == "terminal.output")
    assert streamed == Path(result.stdout_path).read_bytes() == all_output(runtime, request.run_id)
    assert not any(event.kind in {"runtime.native_event", "runtime.protocol_warning", "agent.turn_ended"} for event in events)
    assert not result.session_id and not hasattr(result, "status")
    assert runtime.read(request.run_id, offset=len(streamed))["eof"] is True
    assert Path(result.stderr_path).read_bytes() == b""  # stderr is merged into the same PTY.
    assert stat.S_IMODE(Path(result.stdout_path).stat().st_mode) == 0o600
    assert stat.S_IMODE(Path(result.events_path).parent.stat().st_mode) == 0o700


def test_resize_reaches_native_tty_and_no_new_run_is_created(terminal_scope):
    runtime, request = terminal_scope
    assert runtime.resize(request.run_id, cols=112, rows=41)
    runtime.send(request.run_id, b"size\n")
    wait_for_output(runtime, request.run_id, b"SIZE 41 112\n")
    finish(runtime, request)
    with pytest.raises(ValueError, match="has ended"):
        runtime.send(request.run_id, b"do not replay\n")
    with pytest.raises(ValueError, match="has ended"):
        runtime.resize(request.run_id, cols=80, rows=24)
    assert len(list((runtime.home / "runs").iterdir())) == 1


def test_cancel_cleans_private_process_group_and_child(terminal_scope):
    runtime, request = terminal_scope
    runtime.send(request.run_id, "child\n")
    wait_for_output(runtime, request.run_id, b"CHILD STARTED")
    pid = int((Path(request.cwd) / "child.pid").read_text())
    assert runtime.cancel(request.run_id)
    result = runtime.wait(request.run_id, 5)
    assert result.cancelled and not result.timed_out
    proc = Path(f"/proc/{pid}/stat")
    if proc.exists():
        assert proc.read_text().split()[2] == "Z"
    assert runtime.cancel(request.run_id) is False


def test_terminal_timeout_uses_same_lifecycle(tmp_path, terminal_program):
    source = tmp_path / "source"
    source.mkdir()
    with TerminalRuntime(tmp_path / "state", native_runtime="custom", executable=sys.executable,
                         arguments=["-I", str(terminal_program)]) as runtime:
        request = RuntimeRequest("terminal_timeout", "goal", source, timeout=0.4)
        runtime.start(request)
        result = runtime.wait(request.run_id, 4)
        assert result.timed_out and not result.cancelled and result.process_exit_code != 0


def test_terminal_output_is_bounded_and_error_is_preserved(tmp_path, terminal_program):
    with TerminalRuntime(tmp_path / "state", native_runtime="custom", executable=sys.executable,
                         arguments=["-I", str(terminal_program)]) as runtime:
        request = RuntimeRequest("terminal_limit", "goal", tmp_path, timeout=5, max_stdout_bytes=1024*1024)
        runtime.start(request)
        wait_for_output(runtime, request.run_id, b"READY ")
        runtime.send(request.run_id, "flood\n")
        result = runtime.wait(request.run_id, 5)
        assert result.error == "stdout_limit_exceeded"
        assert Path(result.stdout_path).stat().st_size == request.max_stdout_bytes
        streamed = b"".join(base64.b64decode(event.payload["data"]) for event in runtime.events(request.run_id)
                            if event.kind == "terminal.output")
        assert streamed == Path(result.stdout_path).read_bytes()


def test_nonblocking_input_reports_actual_partial_write_without_retry(terminal_scope):
    runtime, request = terminal_scope
    runtime.send(request.run_id, "pause\n")
    wait_for_output(runtime, request.run_id, b"PAUSED")
    total = 0
    for _ in range(32):
        try:
            written = runtime.send(request.run_id, b"x" * MAX_TERMINAL_CHUNK)
            assert 0 < written <= MAX_TERMINAL_CHUNK
            total += written
        except BlockingIOError:
            break
    else:
        pytest.fail("Nonreading program did not produce expected PTY backpressure")
    assert total > 0
    assert runtime.cancel(request.run_id)
    assert runtime.wait(request.run_id, 5).cancelled


@pytest.mark.parametrize("value", [b"", b"x"*65537, None, 1])
def test_input_validation(terminal_scope, value):
    runtime, request = terminal_scope
    with pytest.raises(ValueError, match="input"):
        runtime.send(request.run_id, value)


@pytest.mark.parametrize("cols,rows", [(0,24), (80,-1), (True,24), (80,1001)])
def test_resize_validation(terminal_scope, cols, rows):
    runtime, request = terminal_scope
    with pytest.raises(ValueError, match="cols/rows"):
        runtime.resize(request.run_id, cols, rows)


def test_read_validation_and_unknown_run(terminal_scope):
    runtime, request = terminal_scope
    for arguments in ({"offset":-1}, {"offset":True}, {"limit":0}, {"limit":65537}):
        with pytest.raises(ValueError):
            runtime.read(request.run_id, **arguments)
    with pytest.raises(ValueError, match="not started"):
        runtime.send("unknown", b"x")
    runtime.cancel(request.run_id)
    with pytest.raises(ValueError, match="is cancelling"):
        runtime.send(request.run_id, b"x")


def test_native_interactive_argv_and_capabilities_do_not_enable_bypass(tmp_path):
    request = RuntimeRequest("native_argv", "--dangerously-bypass-approvals-and-sandbox", tmp_path,
                             session_id="selected-session", model="chosen/model")
    for name in ("claude-code", "codex", "opencode"):
        runtime = TerminalRuntime(tmp_path / name, native_runtime=name)
        command = runtime.command(request)
        assert "--print" not in command and "--json" not in command and "--auto" not in command
        if name != "opencode":
            assert command[-1] == request.prompt and command.index("--") < len(command)-1
        else:
            assert f"--prompt={request.prompt}" in command and "--standalone" in command
        capabilities = runtime.capabilities()
        assert capabilities["runtime"] == name
        assert all(capabilities[key] is True for key in ("terminal", "send", "resize", "start", "events", "resume", "cancel"))
        assert capabilities["structured_receipts"] is False
    codex = TerminalRuntime(tmp_path, native_runtime="codex")
    assert "--sandbox=read-only" in codex.command(replace(request, access="read-only"))
    claude = TerminalRuntime(tmp_path, native_runtime="claude-code")
    with pytest.raises(ValueError, match="read-only"):
        claude.start(replace(request, access="read-only"))
    with pytest.raises(ValueError, match="session_id"):
        codex.start(replace(request, session_id="--bad-option"))


def test_batch_terminal_opt_in_is_declared_not_inferred_from_runtime_name(tmp_path):
    from praxismesh.runtime.acp import ACPRuntime
    from praxismesh.runtime.claude_code import ClaudeCodeRuntime
    from praxismesh.runtime.codex import CodexRuntime
    from praxismesh.runtime.opencode import OpenCodeRuntime
    from praxismesh.runtime.process import ProcessRuntime

    for adapter in (ClaudeCodeRuntime, CodexRuntime, OpenCodeRuntime):
        assert adapter(tmp_path).capabilities()["terminal_opt_in"] is True
        assert adapter(tmp_path).capabilities()["send"] is False
        assert adapter(tmp_path, environment=WorktreeEnvironment(tmp_path / "worktrees")).capabilities()["terminal_opt_in"] is True
        assert adapter(tmp_path, environment=ContainerEnvironment("fixture:1")).capabilities()["terminal_opt_in"] is False
    assert ACPRuntime(tmp_path).capabilities()["terminal_opt_in"] is False
    renamed = ProcessRuntime(tmp_path, executable=sys.executable)
    renamed.name = "claude-code"
    assert renamed.capabilities()["terminal_opt_in"] is False


def test_default_registry_discovers_acp_without_confusing_resume_negotiation(tmp_path):
    from praxismesh.runtime import RuntimeRegistry, discover_runtimes
    from praxismesh.runtime.acp import ACPRuntime

    registry = RuntimeRegistry()
    registry.register("acp", lambda home, **options: ACPRuntime(home, **options))
    adapter = registry.create("acp", tmp_path, required_capabilities=["resume"])
    try:
        capabilities = adapter.capabilities()
        assert capabilities["resume"] is True
        assert capabilities["resume_requires_agent_capability"] == "loadSession"
        assert capabilities["terminal_opt_in"] is False
    finally:
        adapter.close()
    discovered = discover_runtimes(tmp_path)
    assert any(item["runtime"] == "acp" and item["resume"] is True for item in discovered)
    assert not (tmp_path / "runs").exists()


def test_unsupported_environments_and_custom_configuration_are_explicit(tmp_path):
    with pytest.raises(NotImplementedError, match="Local/Worktree"):
        TerminalRuntime(tmp_path, environment=ContainerEnvironment("fixture:1"))
    with pytest.raises(ValueError, match="PTY"):
        TerminalRuntime(tmp_path, native_runtime="acp")
    with pytest.raises(ValueError, match="executable"):
        TerminalRuntime(tmp_path, native_runtime="custom")
    with pytest.raises(ValueError, match="Shell string"):
        TerminalRuntime(tmp_path, arguments="--flag")
    with pytest.raises(ValueError, match="extra arguments"):
        TerminalRuntime(tmp_path, arguments=["--auto"])


def test_pty_works_in_real_worktree_without_copying_dirty_source(tmp_path, terminal_program):
    source = tmp_path / "source"
    source.mkdir()
    subprocess.run(["git", "init", "-q", str(source)], check=True)
    subprocess.run(["git", "-C", str(source), "-c", "user.name=Test User",
                    "-c", "user.email=test@example.invalid", "commit", "-q", "--allow-empty", "-m", "fixture"], check=True)
    original = source / "uncommitted.txt"
    original.write_text("keep user work")
    parent = tmp_path / "worktrees"
    with TerminalRuntime(tmp_path / "state", native_runtime="custom", executable=sys.executable,
                         arguments=["-I", str(terminal_program)],
                         environment=WorktreeEnvironment(parent)) as runtime:
        request = RuntimeRequest("worktree_terminal", "isolated goal", source, timeout=5)
        runtime.start(request)
        output = wait_for_output(runtime, request.run_id, b"READY ")
        ready = json.loads(output.split(b"READY ", 1)[1].split(b"\n", 1)[0])
        worktree = Path(ready["cwd"])
        assert worktree.is_relative_to(parent) and worktree != source
        assert not (worktree / "uncommitted.txt").exists()
        finish(runtime, request)
    assert worktree.is_dir() and original.read_text() == "keep user work"


def test_missing_program_records_launch_failure_not_fake_success(tmp_path):
    runtime = TerminalRuntime(tmp_path / "state", native_runtime="custom", executable="praxismesh-missing-terminal-program")
    assert not runtime.capabilities()["installed"]
    with pytest.raises(FileNotFoundError):
        runtime.start(RuntimeRequest("missing_terminal", "goal", tmp_path))
    assert not (tmp_path / "state" / "runs").exists()
