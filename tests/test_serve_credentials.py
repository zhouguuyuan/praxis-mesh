"""Agent file-based credential handoff never weakens authentication/file permissions."""
import json
import os

import pytest

from praxismesh.serve_credentials import load_or_create_token


def test_token_created_privately_and_reused(tmp_path):
    path = tmp_path / "token"
    token = load_or_create_token(path)
    assert len(token) >= 32
    assert path.stat().st_mode & 0o777 == 0o600
    assert load_or_create_token(path) == token


@pytest.mark.parametrize("kind", ["public", "symlink", "directory", "fifo", "short", "oversized"])
def test_unsafe_token_is_refused_without_repair(tmp_path, kind):
    target = tmp_path / "user-data"
    target.write_text("retained")
    path = tmp_path / "token"
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path, 0o600)
    else:
        path.write_text("x" * (1000 if kind == "oversized" else 40 if kind == "public" else 4))
        path.chmod(0o644 if kind == "public" else 0o600)
    with pytest.raises((ValueError, OSError)):
        load_or_create_token(path)
    assert target.read_text() == "retained"
    if kind == "public":
        assert path.stat().st_mode & 0o777 == 0o644


@pytest.mark.parametrize("explicit", [True, False])
def test_serve_token_file_does_not_print_secret(monkeypatch, tmp_path, capsys, explicit):
    import uvicorn

    from praxismesh import cli

    calls = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: calls.append(app.state.access_token))
    home = tmp_path / "data"
    path = tmp_path / "token" if explicit else home / "api-token"
    arguments = ["--data-home", str(home), "serve"]
    if explicit:
        arguments += ["--token-file", str(path)]
    assert cli.main(arguments) == 0
    captured = capsys.readouterr()
    assert calls == [path.read_text().strip()]
    assert calls[0] not in captured.out + captured.err
    assert "open" in captured.err and "without copying a Bearer token" in captured.err
    assert str(home) in captured.err
    descriptor = json.loads((home / "workbench.json").read_text())
    assert descriptor["token_file"] == str(path)
    assert descriptor["url"] == "http://127.0.0.1:8766"
    assert not list(home.glob("*.sqlite3"))  # Token-directory existence does not prove database readiness.
