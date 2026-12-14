"""Actual temporary Git → authenticated API, read-only status and raw working files versus HEAD."""
import os
import subprocess

import pytest
from fastapi.testclient import TestClient

from praxismesh.sdk import Platform
from praxismesh.server import create_app


@pytest.fixture
def connected(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
    environment.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    def git(*args):
        return subprocess.run(["git", *args], cwd=root, env=environment, text=True, capture_output=True, check=True).stdout.strip()
    git("init", "--quiet", "--initial-branch=main")
    (root / "tracked.txt").write_text("baseline\n")
    (root / "binary.dat").write_bytes(b"\x00\x01\x02")
    git("add", "--", "tracked.txt", "binary.dat")
    git("-c", "user.name=fixture", "-c", "user.email=fixture@example.invalid", "-c", f"core.hooksPath={os.devnull}",
        "commit", "--quiet", "--no-gpg-sign", "-m", "fixture baseline")
    (root / "tracked.txt").write_text("staged version\n")
    git("add", "--", "tracked.txt")
    (root / "tracked.txt").write_text("working version\n")
    (root / "binary.dat").write_bytes(b"\x00\x03\x04")
    (root / "untracked.txt").write_text("untracked body")
    head = git("rev-parse", "HEAD")
    user_index = (root / ".git/index").read_bytes()
    home = tmp_path / "state"
    with Platform(home) as service:
        workspace = service.workspaces.attach(root)
    with TestClient(create_app(home, token="changes-fixture"), base_url="http://127.0.0.1",
                    headers={"Authorization": "Bearer changes-fixture"}) as client:
        yield client, f"/api/workspaces/{workspace.id}/changes", root
    assert git("rev-parse", "HEAD") == head
    assert (root / ".git/index").read_bytes() == user_index
    assert (root / "tracked.txt").read_text() == "working version\n"


def test_real_status_and_worktree_vs_head_consumer(connected):
    client, route, _ = connected
    response = client.get(route)
    assert response.status_code == 200, response.text
    summary = response.json()
    assert summary["status"] == "available" and summary["truncated"] is False
    tracked = next(row for row in summary["files"] if row["path"] == "tracked.txt")
    assert tracked["index_status"] == "M" and tracked["worktree_status"] == "M"
    diff = client.get(route + "/diff", params={"path": "tracked.txt"})
    assert diff.status_code == 200, diff.text
    data = diff.json()
    assert data["status"] == "available" and data["truncated"] is False
    assert data["basis"] == "raw_worktree_vs_head"
    assert "+working version" in data["text"] and "-baseline" in data["text"]
    assert "staged version" not in data["text"]
    binary = client.get(route + "/diff", params={"path": "binary.dat"})
    assert binary.status_code == 200 and binary.json()["status"] == "binary"


@pytest.mark.parametrize("path", ["../outside", "/etc/passwd", ".git/config", "bad\x00path"])
def test_diff_scope_cannot_escape_or_read_git_metadata(connected, path):
    client, route, _ = connected
    response = client.get(route + "/diff", params={"path": path})
    assert response.status_code in {400, 403, 422}, response.text
    assert "baseline" not in response.text


def test_changes_routes_retain_auth_and_do_not_accept_write_operations(connected):
    client, route, _ = connected
    assert client.get(route, headers={"Authorization": ""}).status_code == 401
    assert client.get(route, headers={"Origin": "https://example.invalid"}).status_code == 403
    assert client.post(route).status_code == 405
    assert client.post(route + "/diff", json={"path": "tracked.txt"}).status_code == 405
    assert client.get(route + "/diff").status_code == 422


def test_non_repository_is_not_reported_as_clean(connected):
    client, route, root = connected
    (root / ".git").rename(root / ".fixture-git")
    try:
        response = client.get(route)
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["status"] == "not_repository" and data["files"] == []
        assert data["untracked"] == "not_enumerated"
    finally:
        (root / ".fixture-git").rename(root / ".git")


def test_diff_line_budget_is_explicit_not_empty_success(connected):
    client, route, root = connected
    original = (root / "tracked.txt").read_bytes()
    try:
        (root / "tracked.txt").write_text("bounded line\n" * 4001)
        response = client.get(route + "/diff", params={"path": "tracked.txt"})
        assert response.status_code == 200, response.text
        data = response.json()
        assert data["truncated"] is True and data["reason"] == "line_budget"
        assert data["basis"] == "raw_worktree_vs_head"
    finally:
        (root / "tracked.txt").write_bytes(original)
