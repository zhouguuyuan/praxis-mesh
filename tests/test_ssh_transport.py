"""复用 OpenSSH 配置与自有 loopback sshd；合成程序不代表真实模型或远端生产验收。"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import pwd
import shutil
import socket
import subprocess
import sys
import time

import pytest

from praxismesh.cli import dispatch, parser
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.runtime.environments import SSHEnvironment
from praxismesh.sdk import Platform


def test_ssh_explicit_config_is_one_argument_and_never_copied(tmp_path):
    config = tmp_path / "host config; literal"
    config.write_text("Host fixture\n  Port 12345\n")
    plan = SSHEnvironment("fixture", "/remote/project", config_file=config).prepare(["echo", "a b"], tmp_path)
    assert plan.argv[plan.argv.index("-F") + 1] == str(config)
    assert "-a" in plan.argv and "-x" in plan.argv
    assert str(config) not in json.dumps(plan.metadata)
    assert config.read_text() == "Host fixture\n  Port 12345\n"
    assert plan.close()["cleanup"]["status"] == "remote_unknown"


@pytest.mark.parametrize("value", ["", " ", "host\nconfig", "host\x00config", "host\x7fconfig", 7])
def test_ssh_invalid_config_path_rejected(value):
    with pytest.raises(ValueError, match="本机文件路径"):
        SSHEnvironment("fixture", "/remote/project", config_file=value)


def test_ssh_missing_config_and_directory_fail_before_transport(tmp_path):
    with pytest.raises(FileNotFoundError):
        SSHEnvironment("fixture", "/remote/project", config_file=tmp_path / "missing")
    with pytest.raises(ValueError, match="普通文件"):
        SSHEnvironment("fixture", "/remote/project", config_file=tmp_path)
    plan = SSHEnvironment("fixture", "/remote/project").prepare(["true"], tmp_path)
    assert "-F" not in plan.argv


def test_ssh_native_config_precedence_preserves_security(tmp_path):
    ssh = shutil.which("ssh")
    if ssh is None:
        pytest.skip("未安装 OpenSSH；没有执行配置解析")
    config = tmp_path / "client config"
    config.write_text("Host fixture\n  HostName 127.0.0.1\n  Port 12345\n"
                      "  BatchMode no\n  StrictHostKeyChecking no\n"
                      "  ForwardAgent yes\n  ForwardX11 yes\n  PermitLocalCommand yes\n"
                      "  LocalCommand touch NEVER_EXECUTE\n  ClearAllForwardings no\n")
    plan = SSHEnvironment("fixture", "/remote/project", config_file=config).prepare(["true"], tmp_path)
    result = subprocess.run([ssh, "-G", *plan.argv[1:-1]], capture_output=True, text=True, timeout=10, check=True)
    values = dict(line.split(" ", 1) for line in result.stdout.splitlines())
    assert values["port"] == "12345" and values["hostname"] == "127.0.0.1"
    for key in ("batchmode", "stricthostkeychecking", "clearallforwardings"):
        assert values[key] in {"yes", "true"}, (key, values[key])
    for key in ("forwardagent", "forwardx11", "permitlocalcommand"):
        assert values[key] in {"no", "false"}, (key, values[key])
    assert not (tmp_path / "NEVER_EXECUTE").exists()


@pytest.fixture
def standalone(tmp_path):
    project = tmp_path / "local-project"
    project.mkdir()
    subprocess.run(["git", "init", "-q", str(project)], check=True, timeout=10)
    with Platform(tmp_path / "state", runtime_factory=lambda runtime, home, **options: SyntheticSSHRuntime(home, **options)) as app:
        workspace = app.workspaces.attach(project)
        task = app.tasks.create(workspace.id, "验证合成 SSH 工件与输入传输，不调用模型",
                                acceptance=("可信主机收到真实上下文并产生合成工件；密钥不匹配时不执行",))
        yield app, task


def test_ssh_cli_passes_host_file_without_touching_contents(tmp_path, standalone, monkeypatch):
    app, task = standalone
    config = tmp_path / "trusted-config"
    config.write_text("Host fixture\n  Port 12345\n")
    calls = []
    monkeypatch.setattr(app, "run", lambda *args, **kwargs: calls.append((args, kwargs)))
    args = parser().parse_args(["run", task.id, "--runtime", "claude-code", "--environment", "ssh",
                               "--ssh-target", "fixture", "--remote-cwd", "/remote/project",
                               "--ssh-config", str(config)])
    dispatch(args, app)
    assert len(calls) == 1
    environment = calls[0][1]["environment"]
    assert environment.config_file == config.resolve()
    assert environment.target == "fixture" and environment.remote_cwd == "/remote/project"
    assert config.read_text() == "Host fixture\n  Port 12345\n"
    assert app.tasks.runs(task.id) == []


def test_ssh_cli_rejects_config_on_local_environment(tmp_path, standalone, monkeypatch):
    app, task = standalone
    def forbidden(*args, **kwargs):
        raise AssertionError("参数无效时不得启动 Runtime")
    monkeypatch.setattr(app, "run", forbidden)
    args = parser().parse_args(["run", task.id, "--runtime", "claude-code", "--ssh-config", str(tmp_path / "unused")])
    with pytest.raises(ValueError, match="只适用于"):
        dispatch(args, app)
    assert app.tasks.runs(task.id) == []


class SyntheticSSHRuntime(ClaudeCodeRuntime):
    def command(self, request):
        program = (
            "import json,sys; from pathlib import Path; "
            "Path('received-prompt.txt').write_text(sys.stdin.read()); "
            "Path('transport-artifact.txt').write_text('synthetic SSH artifact'); "
            "print(json.dumps({'type':'result','subtype':'success','is_error':False}))"
        )
        return [sys.executable, "-I", "-c", program]


@contextmanager
def loopback_server(directory):
    """只启动本测试拥有的服务；不使用 sudo、不改用户或系统 ssh 配置。"""
    sshd, keygen = shutil.which("sshd"), shutil.which("ssh-keygen")
    if not sshd or not keygen:
        pytest.fail("已显式启用 loopback 测试，但缺少 sshd/ssh-keygen")
    directory.mkdir(mode=0o700)
    host_key, identity, other_key = (directory / name for name in ("host-key", "identity", "other-host-key"))
    for key in (host_key, identity, other_key):
        subprocess.run([keygen, "-q", "-t", "ed25519", "-N", "", "-f", str(key)], check=True, timeout=10)
    authorized = directory / "authorized_keys"
    authorized.write_text(identity.with_suffix(".pub").read_text())
    authorized.chmod(0o600)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    user = pwd.getpwuid(os.getuid()).pw_name
    server_config = directory / "sshd_config"
    server_config.write_text(
        f"Port {port}\nListenAddress 127.0.0.1\nHostKey {host_key}\n"
        f"PidFile {directory / 'sshd.pid'}\nAuthorizedKeysFile {authorized}\n"
        f"AllowUsers {user}\nStrictModes yes\nUsePAM no\n"
        "PasswordAuthentication no\nKbdInteractiveAuthentication no\n"
        "AuthenticationMethods publickey\nPubkeyAuthentication yes\n"
        "AllowAgentForwarding no\nAllowTcpForwarding no\nX11Forwarding no\nLogLevel VERBOSE\n"
    )
    subprocess.run([sshd, "-t", "-f", str(server_config)], check=True, capture_output=True, text=True, timeout=10)
    log_path = directory / "sshd.log"
    with log_path.open("w") as log:
        server = subprocess.Popen([sshd, "-D", "-e", "-f", str(server_config)], stdout=log, stderr=log, start_new_session=True)
        try:
            deadline = time.monotonic() + 5
            while True:
                if server.poll() is not None:
                    pytest.fail("自有 sshd 启动失败：" + log_path.read_text())
                with socket.socket() as probe:
                    probe.settimeout(0.1)
                    if probe.connect_ex(("127.0.0.1", port)) == 0:
                        break
                if time.monotonic() >= deadline:
                    pytest.fail("自有 sshd 就绪超时：" + log_path.read_text())
                time.sleep(0.03)
            configs = []
            for name, public in (("trusted", host_key), ("mismatch", other_key)):
                known = directory / (name + "-known-hosts")
                key_type, key_data, *_ = public.with_suffix(".pub").read_text().split()
                known.write_text(f"[127.0.0.1]:{port} {key_type} {key_data}\n")
                config = directory / (name + " client config")
                config.write_text(
                    f"Host praxismesh-loopback\n  HostName 127.0.0.1\n  User {user}\n  Port {port}\n"
                    f"  IdentityFile {identity}\n  IdentitiesOnly yes\n  IdentityAgent none\n"
                    f"  UserKnownHostsFile {known}\n  GlobalKnownHostsFile /dev/null\n"
                    "  ControlMaster no\n  ControlPath none\n  ConnectTimeout 3\n  UpdateHostKeys no\n"
                )
                configs.append(config)
            yield configs
        finally:
            if server.poll() is None:
                server.terminate()
                try:
                    server.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    server.kill()
                    server.wait(timeout=5)


@pytest.mark.skipif(os.environ.get("PRAXISMESH_TEST_SSHD") != "1", reason="需显式 PRAXISMESH_TEST_SSHD=1，才启动自有 loopback SSH 服务")
@pytest.mark.parametrize("trusted", [True, False])
def test_ssh_actual_loopback_platform_run_and_host_rejection(tmp_path, standalone, trusted):
    app, task = standalone
    remote = tmp_path / "remote project'; literal"
    remote.mkdir()
    with loopback_server(tmp_path / "loopback-sshd") as configs:
        config = configs[0 if trusted else 1]
        before = config.read_bytes()
        run = app.run(task.id, "claude-code", timeout=10,
                      environment=SSHEnvironment("praxismesh-loopback", str(remote), config_file=config))
        assert config.read_bytes() == before
    assert run.result["environment"]["cleanup"]["status"] == "remote_unknown"
    if trusted:
        assert app.tasks.get(task.id).status == "awaiting_acceptance"
        assert run.process_exit_code == 0 and run.status == "succeeded"
        assert (remote / "transport-artifact.txt").read_text() == "synthetic SSH artifact"
        assert task.goal in (remote / "received-prompt.txt").read_text()
    else:
        assert app.tasks.get(task.id).status == "failed"
        assert run.process_exit_code == 255 and run.status == "failed"
        assert not (remote / "transport-artifact.txt").exists()
        stderr = Path(run.result["stderr_path"]).read_text()
        assert "Host key verification failed" in stderr
