"""SessionStart skips unregistrable directories without bypassing Workspace boundaries/hiding errors."""
import io
import json
from pathlib import Path

import pytest

from praxismesh import cli
from praxismesh.sdk import Platform
from praxismesh.workspaces import WorkspaceManager


@pytest.fixture
def paths(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    state = tmp_path / "state"
    state.mkdir()
    (tmp_path / ".praxismesh.toml").write_text("")
    project = home / "project"
    project.mkdir()
    (project / "pyproject.toml").write_text("[project]\nname = 'fixture'\n")
    alias = tmp_path / "home-link"
    alias.symlink_to(home, target_is_directory=True)
    return {"home": home, "root": Path(home.anchor), "home_alias": alias,
            "platform_data": state, "platform_parent": tmp_path, "project": project, "state": state}


def invoke(monkeypatch, state, cwd, client):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"cwd": str(cwd),
                                                          "hook_event_name": "SessionStart"})))
    return cli.main(["--data-home", str(state), "hook", "--client", client])


@pytest.mark.parametrize("client", ["claude-code", "generic"])
@pytest.mark.parametrize("location", ["home", "root", "home_alias", "platform_data", "platform_parent"])
def test_startup_skips_workspace_boundaries(paths, monkeypatch, capsys, client, location):
    assert invoke(monkeypatch, paths["state"], paths[location], client) == 0
    captured = capsys.readouterr()
    assert captured.err == ""
    result = json.loads(captured.out)
    if client == "claude-code":
        specific = result["hookSpecificOutput"]
        assert specific["hookEventName"] == "SessionStart"
        assert "skipped" in specific["additionalContext"]
        assert "decision" not in result
    else:
        assert result["skipped"] is True
        assert result["workspace"] is None
    with Platform(paths["state"]) as platform:
        assert platform.workspaces.list() == []


@pytest.mark.parametrize("location", ["home", "root", "home_alias", "platform_data", "platform_parent"])
def test_explicit_attach_still_refuses_boundaries(paths, location):
    with Platform(paths["state"]) as platform:
        with pytest.raises(ValueError):
            platform.workspaces.attach(paths[location])
        assert platform.workspaces.list() == []


@pytest.mark.parametrize("client", ["claude-code", "generic"])
def test_real_project_is_still_registered_and_reused(paths, monkeypatch, capsys, client):
    for _ in range(2):
        assert invoke(monkeypatch, paths["state"], paths["project"], client) == 0
        result = json.loads(capsys.readouterr().out)
        with Platform(paths["state"]) as platform:
            workspaces = platform.workspaces.list()
            assert len(workspaces) == 1
            assert workspaces[0].root == str(paths["project"])
            workspace_id = workspaces[0].id
        if client == "claude-code":
            assert workspace_id in result["hookSpecificOutput"]["additionalContext"]
        else:
            assert result["workspace"]["id"] == workspace_id


def test_unexpected_registration_error_is_not_swallowed(paths, monkeypatch, capsys):
    def fail(*args, **kwargs):
        raise ValueError("unexpected registration failure")
    monkeypatch.setattr(WorkspaceManager, "attach", fail)
    assert invoke(monkeypatch, paths["state"], paths["project"], "claude-code") == 2
    captured = capsys.readouterr()
    assert not captured.out
    assert "unexpected registration failure" in captured.err


@pytest.mark.parametrize("payload", [{}, {"cwd": None}, {"cwd": 123}])
def test_invalid_native_payload_still_fails(paths, monkeypatch, capsys, payload):
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
    assert cli.main(["--data-home", str(paths["state"]), "hook", "--client", "claude-code"]) == 2
    assert json.loads(capsys.readouterr().err)["error"]["type"] == "ValueError"
