"""Actual SDK/CLI PTY roundtrip, synthetic native programs without models."""
import base64
import json
import os
from pathlib import Path
import queue
import select
import subprocess
import sys
import threading
import time

import pytest

from praxismesh.cli import main
from praxismesh.runtime import runtime_for
from praxismesh.sdk import Platform

pytestmark = pytest.mark.skipif(os.name != "posix", reason="Requires POSIX PTY")


@pytest.fixture
def scope(tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    executable = tmp_path / "claude"
    executable.write_text("#!" + sys.executable + '''
import fcntl,os,struct,sys,termios,tty
tty.setraw(0)
os.write(1,b"READY\\n")
while True:
    line = sys.stdin.buffer.readline()
    if line == b"finish\\n":
        os.write(1,b'{"type":"result","subtype":"success","is_error":false}\\n')
        break
    if line == b"size\\n":
        rows,cols,_,_=struct.unpack("HHHH",fcntl.ioctl(0,termios.TIOCGWINSZ,b"\\0"*8))
        os.write(1,f"SIZE {rows} {cols}\\n".encode())
    else:
        os.write(1,b"ECHO "+line)
''')
    executable.chmod(0o700)
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, "synthetic PTY", acceptance=["explicit verified output"])
        yield api, workspace, task, executable


def wait_output(api, run_id, expected):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        output = base64.b64decode(api.terminal_read(run_id)["data"], validate=True)
        if expected in output:
            return output
        time.sleep(0.01)
    raise AssertionError(f"Not observed {expected!r}")


def test_sdk_attach_send_resize_logs_and_unknown_receipt(scope):
    api, workspace, task, executable = scope
    started = queue.Queue()
    outcomes = queue.Queue()

    def execute():
        try:
            with Platform(api.store.home, runtime_factory=lambda name, home, **options: runtime_for(name, home, executable=str(executable), **options)) as owner:
                outcomes.put(owner.run(task.id, "claude-code", terminal=True, timeout=8, on_started=started.put))
        except BaseException as exc:
            outcomes.put(exc)

    thread = threading.Thread(target=execute)
    thread.start()
    run_id = started.get(timeout=5)
    try:
        wait_output(api, run_id, b"READY")
        assert api.terminal_capabilities(run_id)["send"] is True
        assert api.run_resize(run_id, rows=31, cols=97)
        assert api.run_send(run_id, "size\n") == 5
        wait_output(api, run_id, b"SIZE 31 97")
        assert api.run_send(run_id, "hello 世界\n") == len("hello 世界\n".encode())
        wait_output(api, run_id, "ECHO hello 世界".encode())
        assert api.run_send(run_id, "finish\n") == 7
        thread.join(timeout=5)
    finally:
        if thread.is_alive():
            api.cancel(run_id)
        thread.join(timeout=5)
    assert not thread.is_alive()
    run = outcomes.get(timeout=1)
    if isinstance(run, BaseException):
        raise run
    # Success-shaped JSON in PTY remains bytes, never promoted to receipts.
    assert run.process_exit_code == 0 and run.status == "unknown"
    assert run.result["receipt"] == {} and run.result["terminal"] is True
    assert api.tasks.get(task.id).status != "succeeded"
    caps = api.terminal_capabilities(run_id)
    assert caps["terminal"] and not caps["active"] and not caps["send"]
    with pytest.raises(ValueError, match="active terminal"):
        api.run_send(run_id, "reopen forbidden")
    page = api.terminal_read(run_id, offset=0, limit=10)
    assert page["next_offset"] == 10
    data = base64.b64decode(page["data"])
    while not page["eof"]:
        page = api.terminal_read(run_id, offset=page["next_offset"], limit=10)
        data += base64.b64decode(page["data"])
    assert b'"subtype":"success"' in data
    assert "terminal.output" in {e["kind"] for e in api.events(workspace.id, task_id=task.id)}
    # Ignore arbitrary result paths; reject directory/file links.
    external = executable.parent / "private.txt"
    external.write_text("private sentinel")
    log = api.store.home / "runs" / run_id / "stdout.terminal"
    log.unlink()
    log.symlink_to(external)
    with pytest.raises(OSError):
        api.terminal_read(run_id)


@pytest.mark.parametrize("offset,limit", [(-1, 1), (True, 1), (0, 65537), (0, False)])
def test_terminal_read_bounds(scope, offset, limit):
    api, _, _, _ = scope
    with pytest.raises(ValueError):
        api.terminal_read("nonexistent", offset=offset, limit=limit)


def test_cli_refuses_non_tty_before_starting_runtime(scope, capsys):
    api, _, task, _ = scope
    assert main(["--data-home", str(api.store.home), "run", task.id, "--runtime", "claude-code", "--terminal"]) == 2
    assert "TTY" in capsys.readouterr().err
    assert api.tasks.runs(task.id) == []


def test_cli_real_tty_bridges_without_shell(scope):
    import pty
    import fcntl
    import struct
    import termios

    api, _, task, executable = scope
    master, slave = pty.openpty()
    fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 27, 88, 0, 0))
    env = dict(os.environ, PATH=str(executable.parent) + os.pathsep + os.environ.get("PATH", ""))
    entry = Path(__file__).resolve().parents[1] / "scripts" / "praxismesh"
    process = subprocess.Popen([sys.executable, str(entry), "--data-home", str(api.store.home), "run", task.id,
                                "--runtime", "claude-code", "--terminal", "--timeout", "8"],
                               stdin=slave, stdout=slave, stderr=slave, env=env, start_new_session=True)
    os.close(slave)
    output = b""
    sent = False
    try:
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            if select.select([master], [], [], 0.05)[0]:
                try:
                    chunk = os.read(master, 65536)
                except OSError:
                    break
                if not chunk:
                    break
                output += chunk
                if b"READY" in output and not sent:
                    os.write(master, b"size\nfinish\n")
                    sent = True
            if process.poll() is not None:
                break
        process.wait(timeout=3)
    finally:
        if process.poll() is None:
            process.terminate()
            process.wait(timeout=3)
        os.close(master)
    assert process.returncode == 2, output.decode(errors="replace")
    assert b"SIZE 27 88" in output
    assert b'"status": "unknown"' in output
    runs = api.tasks.runs(task.id)
    assert len(runs) == 1 and runs[0].result["terminal"] is True
    assert runs[0].process_exit_code == 0
