"""首次启动、刷新及原生任务链路；不依赖开发机的客户端或模型账户。"""
import json
import sys

import pytest

from praxismesh.runtime import RuntimeRequest, runtime_for
from praxismesh.runtime.receipts import classify_receipt
from praxismesh.sdk import Platform


@pytest.fixture
def local_bin(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    directory = tmp_path / ".npm-global" / "bin"
    directory.mkdir(parents=True)
    return directory


def install_dsh(directory):
    package = directory.parent / "lib/node_modules/@deepseek-ai/dsh"
    entry = package / "lib/bin.js"
    entry.parent.mkdir(parents=True)
    (package / "package.json").write_text(json.dumps({
        "name": "@deepseek-ai/dsh", "bin": {"dsh": "lib/bin.js"},
    }))
    entry.write_text("#!" + sys.executable + """
import json, sys
from pathlib import Path
assert sys.argv[1:] in (["headless", "--json", "-"],
                        ["headless", "--json", "--session-id", "session-one", "-"])
assert "测试发现" in sys.stdin.read()
Path("output.txt").write_text("执行结果")
print(json.dumps({"type": "session", "sessionId": "session-one"}))
print(json.dumps({"type": "text", "text": "回答"}))
print(json.dumps({"type": "final", "reason": {"kind": "completed"},
                  "sessionId": "session-one", "text": "回答"}))
""")
    entry.chmod(0o700)
    (directory / "dsh").symlink_to(entry)


def installed(api):
    return {row["runtime"] for row in api.runtime_capabilities() if row["installed"]}


def test_new_machine_refresh_without_launch_or_routing(tmp_path, local_bin, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with Platform(tmp_path / "data") as api:
        assert not installed(api)
        install_dsh(local_bin)
        codex = local_bin / "codex"
        codex.write_text("#!/bin/sh\nexit 1\n")
        codex.chmod(0o700)
        monkeypatch.setattr("subprocess.Popen", lambda *a, **kw: pytest.fail("发现不能执行候选程序"))
        assert installed(api) == {"dsh", "codex"}
        (local_bin / "dsh").unlink()
        assert installed(api) == {"codex"}
        assert not (tmp_path / "data/config.toml").exists()


def test_installed_cli_uses_current_machine(tmp_path, local_bin, capsys):
    from praxismesh.cli import main

    args = ["--data-home", str(tmp_path / "state"), "runtimes", "--installed"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == []
    install_dsh(local_bin)
    assert main(args) == 0
    row, = json.loads(capsys.readouterr().out)
    assert row["runtime"] == "dsh" and row["provider_status"] == "unverified"


def test_homonym_is_not_deepseek(tmp_path, local_bin, monkeypatch):
    install_dsh(local_bin)
    other = tmp_path / "dsh"
    other.write_text("#!/bin/sh\nexit 0\n")
    other.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    with runtime_for("dsh", tmp_path) as runtime:
        assert not runtime.capabilities()["installed"]
        with pytest.raises(FileNotFoundError, match="DeepSeek"):
            runtime.start(RuntimeRequest("wrong", "测试发现", tmp_path))


def test_discovered_dsh_enters_organization_and_waits_for_acceptance(tmp_path, local_bin):
    install_dsh(local_bin)
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "data") as api:
        workspace = api.workspaces.attach(project)
        task = api.create_task(workspace.id, "测试发现", acceptance=("写入文件",))
        assert installed(api) == {"dsh"}
        assert not api.tasks.runs(task.id)
        run = api.run(task.id, "dsh")
        assert run.status == "succeeded", run.result
        assert run.session_id == "session-one"
        execution, = api.organization.executions(task_id=task.id)
        assert api.organization.get_agent(execution.agent_id).runtime == "dsh"
        assert (project / "output.txt").read_text() == "执行结果"
        assert api.tasks.get(task.id).status == "awaiting_acceptance"
        messages = [e for e in api.events(workspace.id, task_id=task.id) if e["kind"] == "agent.message"]
        assert len(messages) == 1
        with runtime_for("dsh", tmp_path) as adapter:
            request = RuntimeRequest("resume", "测试发现", project, session_id=run.session_id)
            adapter.resume(request)
            assert adapter.wait("resume", 5).process_exit_code == 0
            with pytest.raises(ValueError, match="model"):
                adapter.start(RuntimeRequest("model", "测试发现", project, model="override"))


def test_dsh_requires_explicit_final_and_preserves_denials(tmp_path):
    with runtime_for("dsh", tmp_path) as runtime:
        final = {"type": "final", "text": "回答", "sessionId": "session-x", "reason": None}
        assert classify_receipt(runtime.normalize(final)[-1].payload, 0)["status"] == "unknown"
        final["reason"] = {"kind": "error", "error": {"code": "permission_denied"}}
        assert classify_receipt(runtime.normalize(final)[-1].payload, 1)["status"] == "blocked"
        final["reason"] = {"kind": "completed"}
        assert classify_receipt(runtime.normalize(final)[-1].payload, 1)["status"] == "failed"
