"""部署入口拒绝接管未知状态，并把 installed 与 ready 分开。"""
import json
import subprocess

import pytest

from scripts import bootstrap


def test_unknown_prefix_is_untouched(tmp_path):
    prefix = tmp_path / "existing"
    prefix.mkdir(mode=0o700)
    saved = prefix / "user-file"
    saved.write_text("preserve")
    with pytest.raises(bootstrap.BootstrapError, match="拒绝接管"):
        bootstrap.claim_prefix(prefix)
    assert [p.name for p in prefix.iterdir()] == ["user-file"]
    assert saved.read_text() == "preserve"


def test_owned_prefix_reuses_data_but_rejects_live_lock(tmp_path):
    prefix = tmp_path / "instance"
    with bootstrap.claim_prefix(prefix):
        (prefix / "data").mkdir()
        saved = prefix / "data" / "user-artifact"
        saved.write_text("retained")
        with pytest.raises(bootstrap.BootstrapError, match="正在安装或前台运行"):
            bootstrap.claim_prefix(prefix)
    with bootstrap.claim_prefix(prefix):
        assert saved.read_text() == "retained"


@pytest.mark.parametrize("linked", ["prefix", "ancestor", "venv", "data", "api-token"])
def test_symlink_targets_are_not_adopted(tmp_path, linked):
    target = tmp_path / "untouched"
    target.mkdir(mode=0o700)
    prefix = tmp_path / "instance"
    if linked == "prefix":
        prefix.symlink_to(target, target_is_directory=True)
    elif linked == "ancestor":
        parent = tmp_path / "linked-parent"
        parent.symlink_to(target, target_is_directory=True)
        prefix = parent / "instance"
    else:
        with bootstrap.claim_prefix(prefix):
            (prefix / linked).symlink_to(target, target_is_directory=True)
    with pytest.raises(bootstrap.BootstrapError, match="符号链接"):
        bootstrap.claim_prefix(prefix)
    assert list(target.iterdir()) == []


def test_api_source_copy_does_not_import_workbench_or_user_state(tmp_path, monkeypatch):
    source = tmp_path / "source"
    source.mkdir()
    for name in ("pyproject.toml", "README.md", "LICENSE", "THIRD_PARTY_NOTICES.md"):
        (source / name).write_text("input")
    package = source / "praxismesh"
    package.mkdir()
    (package / "__init__.py").write_text("# core")
    (package / "_web").mkdir()
    (package / "_web" / "index.html").write_text("old build")
    for name in (".praxismesh.toml", ".env", "credentials.json"):
        (source / name).write_text("private")
    monkeypatch.setattr(bootstrap, "SOURCE", source)
    candidate = bootstrap.source_candidate(tmp_path / "candidate", api_only=True)
    assert (candidate / "praxismesh" / "__init__.py").is_file()
    assert not (candidate / "praxismesh" / "_web").exists()
    assert not (candidate / ".praxismesh.toml").exists()
    assert not (candidate / ".env").exists()
    assert not (candidate / "credentials.json").exists()


def test_install_only_is_not_reported_as_running(tmp_path, monkeypatch, capsys):
    prefix = tmp_path / "instance"
    monkeypatch.setattr(bootstrap, "install", lambda *a, **kw: {"version": "test", "workbench_bundled": False})
    monkeypatch.setattr(bootstrap, "serve", lambda *a, **kw: pytest.fail("must not start"))
    assert bootstrap.main(["--prefix", str(prefix), "--api-only", "--no-serve"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "installed"
    assert "url" not in result
    assert result["workbench_bundled"] is False


def test_child_exit_is_not_ready(tmp_path):
    child = subprocess.Popen([bootstrap.sys.executable, "-c", "raise SystemExit(7)"])
    child.wait(timeout=5)
    with pytest.raises(bootstrap.BootstrapError, match="exit=7"):
        bootstrap.await_ready(child, "http://127.0.0.1:1", tmp_path / "token", require_web=False)


def test_bad_wheel_fails_before_creating_target(tmp_path, capsys):
    prefix = tmp_path / "instance"
    assert bootstrap.main(["--prefix", str(prefix), "--wheel", str(tmp_path / "missing.whl")]) == 2
    assert not prefix.exists()
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_subprocess_failure_is_nonzero_machine_readable(tmp_path, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise subprocess.CalledProcessError(7, ["pip", "install"])
    monkeypatch.setattr(bootstrap, "install", fail)
    assert bootstrap.main(["--prefix", str(tmp_path / "instance"), "--no-serve"]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "error"
    assert "7" in result["error"]


def test_occupied_port_does_not_create_instance(tmp_path, capsys):
    import socket
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        prefix = tmp_path / "instance"
        assert bootstrap.main(["--prefix", str(prefix), "--port", str(listener.getsockname()[1])]) == 2
        assert not prefix.exists()
        assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_optional_gateway_has_explicit_unconfigured_status(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(bootstrap, "install", lambda *a, **kw: {"version": "test", "workbench_bundled": False})
    calls = []
    def install_gateway(prefix):
        calls.append(prefix)
        return {"status": "installed_unconfigured", "version": "0.1.0", "command": "llm-gateway"}
    monkeypatch.setattr(bootstrap, "install_gateway", install_gateway)
    prefix = tmp_path / "instance"
    assert bootstrap.main(["--prefix", str(prefix), "--api-only", "--no-serve", "--with-gateway"]) == 0
    assert calls == [prefix]
    assert json.loads(capsys.readouterr().out)["gateway"]["status"] == "installed_unconfigured"


def test_gateway_copy_excludes_configuration_and_credentials(tmp_path, monkeypatch):
    from types import SimpleNamespace

    root = tmp_path / "source"
    source = root / "llm_gateway"
    package = source / "llm_gateway"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("# gateway")
    (source / "pyproject.toml").write_text("# metadata")
    (source / "config").mkdir()
    (source / "config" / "providers.live.yaml").write_text("private")
    prefix = tmp_path / "instance"
    prefix.mkdir()
    monkeypatch.setattr(bootstrap, "SOURCE", root)
    inspected = []
    def run(command, *, cwd=None):
        candidate = bootstrap.Path(command[-1])
        assert (candidate / "llm_gateway" / "__init__.py").is_file()
        assert not (candidate / "config").exists()
        inspected.append(True)
    monkeypatch.setattr(bootstrap, "run", run)
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout="0.1.0\n"))
    assert bootstrap.install_gateway(prefix)["status"] == "installed_unconfigured"
    assert inspected == [True]
    assert (source / "config" / "providers.live.yaml").read_text() == "private"


def test_cancel_build_cleans_only_its_own_process_group(tmp_path, monkeypatch):
    import os
    import time

    ready = tmp_path / "child-pid"
    original_popen = subprocess.Popen
    parent = []
    def popen(*args, **kwargs):
        child = original_popen(*args, **kwargs)
        parent.append(child)
        original_wait = child.wait
        first = True
        def wait(timeout=None):
            nonlocal first
            if first:
                first = False
                deadline = time.monotonic() + 5
                while not ready.exists():
                    if time.monotonic() >= deadline:
                        pytest.fail("child startup timed out")
                    time.sleep(0.01)
                raise KeyboardInterrupt
            return original_wait(timeout=timeout)
        child.wait = wait
        return child
    monkeypatch.setattr(bootstrap.subprocess, "Popen", popen)
    program = """
import signal, subprocess, sys, time
from pathlib import Path
child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'])
def stop(*args):
    child.terminate()
    child.wait()
    raise SystemExit(0)
signal.signal(signal.SIGTERM, stop)
Path(sys.argv[1]).write_text(str(child.pid))
time.sleep(60)
"""
    with pytest.raises(KeyboardInterrupt):
        bootstrap.run([bootstrap.sys.executable, "-c", program, str(ready)])
    assert parent[0].poll() is not None
    with pytest.raises(ProcessLookupError):
        os.kill(int(ready.read_text()), 0)


@pytest.mark.parametrize("arguments", [["--client", "claude-code"], ["--client-home", "/tmp/client"],
                                       ["--client-scope", "project"]])
def test_client_requires_explicit_destination(tmp_path, capsys, arguments):
    prefix = tmp_path / "instance"
    assert bootstrap.main(["--prefix", str(prefix), *arguments]) == 2
    assert not prefix.exists()
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_missing_client_home_fails_before_installation(tmp_path, monkeypatch, capsys):
    prefix = tmp_path / "instance"
    monkeypatch.setattr(bootstrap, "install", lambda *a, **kw: pytest.fail("must not install first"))
    assert bootstrap.main(["--prefix", str(prefix), "--client", "codex",
                           "--client-home", str(tmp_path / "missing-user")]) == 2
    assert not prefix.exists()
    assert json.loads(capsys.readouterr().out)["status"] == "error"


def test_client_uses_installed_producer_and_preserves_activation(tmp_path, monkeypatch):
    from types import SimpleNamespace

    seen = []
    expected = {"status": "installed", "activation": "next_session"}
    def run(command, **kwargs):
        seen.append(command)
        return SimpleNamespace(returncode=0, stdout=json.dumps(expected))
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    result = bootstrap.install_client(tmp_path, client="claude-code", client_home=tmp_path / "client home", scope="user")
    assert result == expected
    assert seen[0][:4] == [str(tmp_path / "venv/bin/python"), "-I", "-m", "praxismesh"]
    assert seen[0][-1] == "--apply"
    assert str(tmp_path / "client home") in seen[0]
    assert str(tmp_path / "data") in seen[0]


def test_client_conflict_never_emits_ready_and_stops_owned_server(tmp_path, monkeypatch, capsys):
    class Child:
        pid = 123
        returncode = None
        def poll(self):
            return self.returncode
        def terminate(self):
            self.returncode = 0
        def wait(self, timeout=None):
            return self.returncode
    child = Child()
    monkeypatch.setattr(bootstrap.subprocess, "Popen", lambda *a, **kw: child)
    monkeypatch.setattr(bootstrap, "choose_port", lambda port: 1234)
    monkeypatch.setattr(bootstrap, "await_ready", lambda *a, **kw: {"version": "test"})
    def conflict(*a, **kw):
        raise bootstrap.BootstrapError("client conflict")
    monkeypatch.setattr(bootstrap, "install_client", conflict)
    with pytest.raises(bootstrap.BootstrapError, match="client conflict"):
        bootstrap.serve(tmp_path, 0, api_only=True, installed={"version": "test"},
                        client="claude-code", client_home=tmp_path / "client")
    assert child.poll() == 0
    assert "ready" not in capsys.readouterr().out


@pytest.mark.parametrize("arguments", [["--api-only"], ["--no-serve"]])
def test_open_browser_requires_running_workbench(tmp_path, monkeypatch, capsys, arguments):
    monkeypatch.setattr(bootstrap, "install", lambda *a, **kw: pytest.fail("must not install"))
    prefix = tmp_path / "instance"
    assert bootstrap.main(["--prefix", str(prefix), "--open-browser", *arguments]) == 2
    assert not prefix.exists()
    assert "--open-browser" in json.loads(capsys.readouterr().out)["error"]


def test_open_browser_uses_installed_opener_without_secret_argument(tmp_path, monkeypatch):
    from types import SimpleNamespace

    seen = []
    expected = {"opened": True, "url": "http://127.0.0.1:1234"}
    def run(command, **kwargs):
        seen.append((command, kwargs))
        return SimpleNamespace(returncode=0, stdout=json.dumps(expected))
    monkeypatch.setattr(bootstrap.subprocess, "run", run)
    assert bootstrap.open_browser(tmp_path, expected["url"]) == expected
    command, options = seen[0]
    assert command[:4] == [str(tmp_path / "venv/bin/python"), "-I", "-m", "praxismesh"]
    assert command[6:9] == ["open", "--url", expected["url"]]
    assert command[-2:] == ["--token-file", str(tmp_path / "api-token")]
    assert options["stdout"] is subprocess.PIPE


@pytest.mark.parametrize("result", [(2, ""), (0, "not json"), (0, "{}")])
def test_open_browser_failure_is_not_success(tmp_path, monkeypatch, result):
    from types import SimpleNamespace

    code, output = result
    monkeypatch.setattr(bootstrap.subprocess, "run", lambda *a, **kw:
                        SimpleNamespace(returncode=code, stdout=output))
    with pytest.raises(bootstrap.BootstrapError):
        bootstrap.open_browser(tmp_path, "http://127.0.0.1:1234")
