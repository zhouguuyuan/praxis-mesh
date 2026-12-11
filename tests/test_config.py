import io
import json

import pytest

from praxismesh.cli import main
from praxismesh.config import resolve


def test_merge_precedence(tmp_path):
    home = tmp_path / "data"
    project = tmp_path / "project"
    home.mkdir()
    project.mkdir()
    (home / "config.toml").write_text('runtime="claude-code"\nmodel="user-model"\ntimeout=60\n')
    (project / ".praxismesh.toml").write_text('model="project-model"\ntimeout=30\n')
    result = resolve(home, project, timeout=10)
    assert result == dict(runtime="claude-code", model="project-model", timeout=10)
    assert resolve(home, project)["timeout"] == 30


@pytest.mark.parametrize("content", ['permissions="all"', 'timeout=-1', 'timeout=inf', 'runtime="shell"', 'model="--permission-mode=bypassPermissions"'])
def test_config_rejects_permission_and_invalid_values(tmp_path, content):
    (tmp_path / "config.toml").write_text(content)
    with pytest.raises(ValueError):
        resolve(tmp_path)


def test_hook_explicit_cwd_no_source_write(tmp_path, monkeypatch, capsys):
    project = tmp_path / "project"
    project.mkdir()
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(project)})))
    assert main(["--data-home", str(tmp_path / "data"), "hook"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["workspace"]["root"] == str(project)
    assert not list(project.iterdir())


def test_hook_never_reads_transcript_as_cwd(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO('{"transcript_path":"/not/to/read"}'))
    assert main(["--data-home", str(tmp_path / "data"), "hook"]) == 2
    assert "cwd" in json.loads(capsys.readouterr().err)["error"]["message"]


def test_mcp_cli_forwards_scope_without_stdout(tmp_path, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr("praxismesh.mcp_server.main", lambda args: seen.append(args) or 0)
    assert main(["--data-home", str(tmp_path / "data"), "mcp", "--workspace-id", "wsp_selected", "--task-id", "task_selected", "--enable-execution"]) == 0
    assert seen == [["--workspace-id", "wsp_selected", "--data-home", str(tmp_path / "data"), "--task-id", "task_selected", "--enable-execution"]]
    assert capsys.readouterr().out == ""


def test_status_does_not_claim_unmeasured_production_state(tmp_path, capsys):
    assert main(["--data-home", str(tmp_path / "data"), "status"]) == 0
    status = json.loads(capsys.readouterr().out)
    assert status["production_deployment"] == "not_inspected"
    assert status["this_command_model_calls"] == 0


def test_semantic_cli_requires_explicit_execute(tmp_path, capsys):
    project = tmp_path / "project"
    project.mkdir()
    home = tmp_path / "data"
    assert main(["--data-home", str(home), "workspace", "attach", str(project)]) == 0
    workspace = json.loads(capsys.readouterr().out)
    assert main(["--data-home", str(home), "map", "understand", workspace["id"], "--sub-runtime", "claude-code", "--super-runtime", "claude-code"]) == 2
    assert "execute" in json.loads(capsys.readouterr().err)["error"]["message"]
