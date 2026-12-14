"""Bounded logs/actual synthetic local processes, without models or production state."""
import base64
import os
import sys

import pytest
from fastapi.testclient import TestClient

from praxismesh.runtime.process import ProcessRuntime
from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def scope(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, "Synthetic log test", acceptance=("Raw output bytes readable",))
        run = api.tasks.create_run(task.id, "fixture")
        directory = api.store.home / "runs" / run.id
        directory.mkdir(parents=True)
        yield api, task, run, directory


def raw(chunk):
    assert chunk["encoding"] == "base64"
    return base64.b64decode(chunk["data"], validate=True)


def test_pages_active_empty_missing_and_terminal(scope):
    api, task, run, directory = scope
    assert not api.run_logs(run.id)["available"]
    assert not api.run_logs(run.id)["eof"]
    (directory / "stderr.log").touch()
    empty = api.run_logs(run.id, stream="stderr")
    assert empty["available"] and raw(empty) == b"" and not empty["eof"]
    data = "你好\n".encode() + b"\xff\x00"
    (directory / "stdout.jsonl").write_bytes(data)
    first = api.run_logs(run.id, limit=2)
    assert raw(first) == data[:2] and first["next_offset"] == 2
    second = api.run_logs(run.id, offset=2)
    assert raw(first) + raw(second) == data and not second["eof"]
    api.tasks.finish_run(run.id, "unknown", {"stdout_path": "/etc/passwd"})
    last = api.run_logs(run.id, offset=len(data))
    assert raw(last) == b"" and last["eof"]
    assert api.tasks.get(task.id).status == "unknown"
    (directory / "stdout.jsonl").unlink()
    missing = api.run_logs(run.id)
    assert not missing["available"] and missing["eof"]
    with pytest.raises(ValueError, match="Run does not exist"):
        api.run_logs("run_nonexistent")


@pytest.mark.parametrize("options", [
    {"offset": -1}, {"offset": True}, {"offset": 2**63}, {"offset": 0.1},
    {"limit": 0}, {"limit": 65537}, {"limit": False},
    {"stream": "../events.jsonl"}, {"stream": []},
])
def test_invalid_parameters(scope, options):
    with pytest.raises(ValueError):
        scope[0].run_logs(scope[2].id, **options)


def test_offset_beyond_end_and_limit(scope):
    api, _, run, directory = scope
    (directory / "stdout.jsonl").write_bytes(b"x" * 70000)
    assert len(raw(api.run_logs(run.id, limit=65536))) == 65536
    with pytest.raises(ValueError, match="current log end"):
        api.run_logs(run.id, offset=70001)


@pytest.mark.parametrize("kind", ["symlink", "hardlink", "fifo", "directory", "parent_symlink"])
def test_unsafe_files_refused(scope, tmp_path, kind):
    api, _, run, directory = scope
    external = tmp_path / "secret"
    external.write_bytes(b"must not read")
    log = directory / "stdout.jsonl"
    if kind == "symlink":
        log.symlink_to(external)
    elif kind == "hardlink":
        os.link(external, log)
    elif kind == "fifo":
        os.mkfifo(log)
    elif kind == "directory":
        log.mkdir()
    else:
        directory.rmdir()
        directory.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(OSError):
        api.run_logs(run.id)


def test_pty_log_name_and_legacy_terminal_contract(scope):
    api, _, run, directory = scope
    data = b"raw pty\xff"
    (directory / "stdout.terminal").write_bytes(data)
    api.tasks.finish_run(run.id, "unknown", {"terminal": True})
    assert raw(api.run_logs(run.id)) == data
    assert raw(api.terminal_read(run.id)) == data
    assert not api.run_logs(run.id, stream="stderr")["available"]


def test_http_auth_scope_validation_and_errors(scope, tmp_path):
    api, task, run, directory = scope
    (directory / "stdout.jsonl").write_bytes(b"raw output")
    other = api.tasks.create(task.workspace_id, "Another task", acceptance=("Isolation",))
    path = f"/api/tasks/{task.id}/runs/{run.id}/logs"
    headers = {"Authorization": "Bearer logs-test-only"}
    with TestClient(create_app(api.store.home, token="logs-test-only"), base_url="http://127.0.0.1") as client:
        assert client.get(path).status_code == 401
        response = client.get(path, headers=headers)
        assert response.status_code == 200
        assert raw(response.json()) == b"raw output"
        assert response.headers["cache-control"] == "no-store"
        assert client.get(f"/api/tasks/{other.id}/runs/{run.id}/logs", headers=headers).status_code == 403
        for query in ("stream=events", "offset=-1", "offset=9223372036854775808", "limit=65537", "limit=0", "offset=true"):
            assert client.get(path + "?" + query, headers=headers).status_code == 422
        assert client.get(path + "?offset=999", headers=headers).status_code == 400
        assert client.get(path + "?stream=stderr", headers=headers).json()["available"] is False
        log = directory / "stdout.jsonl"
        log.unlink()
        log.symlink_to(tmp_path / "not-public")
        response = client.get(path, headers=headers)
        assert response.status_code == 409 and str(tmp_path) not in response.text


def test_real_batch_process_logs(tmp_path):
    class FixtureRuntime(ProcessRuntime):
        name = "logs-fixture"
        def command(self, request):
            return [sys.executable, "-I", "-c", 'import os; os.write(1,b\'{"text":"hello"}\\n\'); os.write(2,"Error".encode()+b"\\xff")']

    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state", runtime_factory=lambda name, home, **options: FixtureRuntime(home)) as api:
        workspace = api.workspaces.attach(project)
        task = api.tasks.create(workspace.id, "Actual synthetic process", acceptance=("Never automatically complete tasks",))
        run = api.run(task.id, "logs-fixture", timeout=5)
        assert run.process_exit_code == 0
        assert raw(api.run_logs(run.id)) == b'{"text":"hello"}\n'
        assert raw(api.run_logs(run.id, stream="stderr")) == "Error".encode() + b"\xff"
        assert api.run_logs(run.id)["eof"]
        assert api.tasks.get(task.id).status != "succeeded"
