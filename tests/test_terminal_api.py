"""WebSocket → public SDK → actual temporary PTY, without models/system shells/production sessions."""
import base64
from pathlib import Path
import sys
import threading
import time

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from praxismesh.sdk import Platform
from praxismesh.server import create_app
from praxismesh.runtime.terminal import TerminalRuntime

TOKEN = "terminal-api-test-only"
ORIGIN = {"Origin": "http://127.0.0.1"}


def receive_until(socket, predicate, observed):
    for _ in range(60):
        frame = socket.receive_json()
        observed.append(frame)
        if predicate(frame):
            return frame
    raise AssertionError("Expected result not observed within bounded terminal frames")


def output(observed):
    return b"".join(base64.b64decode(frame["data"]) for frame in observed if frame.get("type") == "output")


@pytest.fixture
def live_terminal(tmp_path):
    home, project = tmp_path / "state", tmp_path / "project"
    project.mkdir()
    script = tmp_path / "echo_pty.py"
    script.write_text("""import os
from pathlib import Path
Path('ready').write_text('fixture')
os.write(1,b'NONUTF8:\\xff\\n')
while True:
 line=input()
 if line=='exit': break
 if line=='size':
  size=os.get_terminal_size(0)
  print('SIZE:'+str(size.lines)+':'+str(size.columns),flush=True)
 else: print('REPLY:'+line,flush=True)
""")
    def factory(name, state, **options):
        return TerminalRuntime(state, native_runtime="custom", executable=sys.executable, arguments=(str(script),))
    with Platform(home) as service:
        workspace = service.workspaces.attach(project)
        task = service.tasks.create(workspace.id, "Temporary PTY protocol test", acceptance=("Input/output/cancellation preserve native facts",))
    results, errors = [], []
    def run():
        try:
            with Platform(home, runtime_factory=factory) as service:
                results.append(service.run(task.id, "fixture-pty", terminal=True, timeout=10))
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=run)
    thread.start()
    try:
        deadline = time.monotonic() + 5
        while not (project / "ready").exists() and time.monotonic() < deadline and thread.is_alive():
            threading.Event().wait(0.01)
        assert (project / "ready").exists(), errors
        with Platform(home) as service:
            run_id = service.tasks.runs(task.id)[0].id
        yield home, workspace.id, task.id, run_id
    finally:
        with Platform(home) as service:
            for run_row in service.tasks.runs(task.id):
                if run_row.status in {"pending", "running"}:
                    service.cancel(run_row.id)
        thread.join(5)
        assert not thread.is_alive()
        assert not errors, errors


def client_for(home):
    return TestClient(create_app(home, token=TOKEN), base_url="http://127.0.0.1")


@pytest.mark.parametrize("headers,path", [
    ({}, "/api/tasks/a/runs/b/terminal"),
    ({"Origin": "https://outside.invalid"}, "/api/tasks/a/runs/b/terminal"),
    ({**ORIGIN, "Host": "outside.invalid"}, "/api/tasks/a/runs/b/terminal"),
    (ORIGIN, "/api/tasks/a/runs/b/terminal?token=not-allowed"),
])
def test_terminal_rejects_host_origin_and_query_token(tmp_path, headers, path):
    with client_for(tmp_path / "state") as client:
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect("ws://127.0.0.1" + path, headers=headers):
                pass


def test_terminal_requires_auth_before_any_run_lookup(tmp_path):
    with client_for(tmp_path / "state") as client:
        with client.websocket_connect("ws://127.0.0.1/api/tasks/a/runs/b/terminal", headers=ORIGIN) as socket:
            socket.send_json({"type": "auth", "token": "wrong"})
            with pytest.raises(WebSocketDisconnect):
                socket.receive_json()
    assert not (tmp_path / "state").exists()


def test_real_terminal_roundtrip_binary_output_and_resize(live_terminal):
    home, _, task_id, run_id = live_terminal
    path = f"/api/tasks/{task_id}/runs/{run_id}/terminal"
    observed = []
    with client_for(home) as client:
        capabilities = client.get(path, headers={"Authorization": "Bearer " + TOKEN}).json()
        assert capabilities["terminal"] and capabilities["send"]
        with client.websocket_connect("ws://127.0.0.1" + path, headers=ORIGIN) as socket:
            socket.send_json({"type": "auth", "token": TOKEN})
            assert socket.receive_json()["type"] == "ready"
            receive_until(socket, lambda frame: b"NONUTF8:\xff" in output(observed), observed)
            socket.send_json({"type": "resize", "rows": 33, "cols": 97})
            resized = receive_until(socket, lambda frame: frame["type"] == "resize_ack", observed)
            assert resized["resized"] is True
            socket.send_json({"type": "input", "data": "size\n"})
            receive_until(socket, lambda frame: frame["type"] == "input_ack", observed)
            if b"SIZE:33:97" not in output(observed):
                receive_until(socket, lambda frame: b"SIZE:33:97" in output(observed), observed)
            socket.send_json({"type": "input", "data": "你好\n"})
            ack = receive_until(socket, lambda frame: frame["type"] == "input_ack", observed)
            assert ack["requested"] == ack["written"] == len("你好\n".encode())
            assert ack["automatic_retry"] is False
            if "REPLY:你好".encode() not in output(observed):
                receive_until(socket, lambda frame: "REPLY:你好".encode() in output(observed), observed)
        # Closing browser transport never cancels/reopens/revives native processes.
        with Platform(home) as service:
            assert service.terminal_capabilities(run_id)["active"] is True
            assert len(service.tasks.runs(task_id)) == 1


def test_terminal_refuses_cross_task_and_oversized_frames(live_terminal):
    home, workspace_id, task_id, run_id = live_terminal
    with Platform(home) as service:
        other = service.tasks.create(workspace_id, "Another task", acceptance=("Cannot attach another Task’s terminal",))
    with client_for(home) as client:
        with client.websocket_connect(f"ws://127.0.0.1/api/tasks/{other.id}/runs/{run_id}/terminal", headers=ORIGIN) as socket:
            socket.send_json({"type": "auth", "token": TOKEN})
            assert "does not belong" in socket.receive_json()["detail"]
        with client.websocket_connect(f"ws://127.0.0.1/api/tasks/{task_id}/runs/{run_id}/terminal", headers=ORIGIN) as socket:
            socket.send_json({"type": "auth", "token": TOKEN})
            assert socket.receive_json()["type"] == "ready"
            socket.send_json({"type": "input", "data": "x" * 65_536})
            observed = []
            error = receive_until(socket, lambda frame: frame["type"] == "error", observed)
            assert "64 KiB" in error["detail"]
