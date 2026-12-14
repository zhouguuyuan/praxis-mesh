"""Temporary Git worktree commit protection, without committing/cleaning user repositories."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from praxismesh.runtime import RuntimeRequest
from praxismesh.runtime.environments import WorktreeEnvironment
from test_runtime_extensions import FixtureRuntime, git_project  # noqa: F401


def git(root, *arguments):
    return subprocess.run(
        ["git", "-C", str(root), *arguments], check=True,
        text=True, capture_output=True, timeout=5,
    ).stdout.strip()


def commit(root):
    # Only newly created test repositories/files, never current-checkout commits.
    git(root, "-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
        "commit", "--allow-empty", "-qm", "synthetic task output")


@pytest.mark.parametrize("artifact", [True, False], ids=["committed-file", "empty-commit"])
def test_clean_status_does_not_authorize_deleting_new_commits(tmp_path, git_project, artifact):
    initial_head = git(git_project, "rev-parse", "HEAD")
    plan = WorktreeEnvironment(tmp_path / "isolated", remove_clean=True).prepare(
        [sys.executable, "-c", "pass"], git_project,
    )
    if artifact:
        (plan.cwd / "artifact.txt").write_text("committed but undelivered")
        git(plan.cwd, "add", "artifact.txt")
    commit(plan.cwd)
    head = git(plan.cwd, "rev-parse", "HEAD")
    assert head != initial_head
    assert git(plan.cwd, "status", "--porcelain=v1") == ""
    result = plan.close()
    assert result["cleanup"]["status"] == "retained", "Clean index does not mean new commits delivered"
    assert git(plan.cwd, "rev-parse", "HEAD") == head
    assert result["initial_head"] == initial_head
    assert result["cleanup"]["head"] == head
    assert git(git_project, "rev-parse", "HEAD") == initial_head
    if artifact:
        assert (plan.cwd / "artifact.txt").read_text() == "committed but undelivered"


def test_runtime_keeps_clean_committed_artifact_after_process_exit(tmp_path, git_project):
    script = tmp_path / "synthetic-committer.py"
    script.write_text(
        "from pathlib import Path\nimport subprocess\n"
        "Path('artifact.txt').write_text('runtime committed artifact')\n"
        "subprocess.run(['git','add','artifact.txt'],check=True)\n"
        "subprocess.run(['git','-c','user.name=Fixture','-c','user.email=fixture@example.invalid',"
        "'commit','-qm','synthetic output'],check=True)\nprint('{}')\n"
    )
    environment = WorktreeEnvironment(tmp_path / "isolated", remove_clean=True)
    with FixtureRuntime(tmp_path / "state", script, environment=environment) as runtime:
        request = RuntimeRequest("committed_output", "Synthetic commit for this test", git_project, timeout=8)
        runtime.start(request)
        result = runtime.wait(request.run_id, 10)
    assert result.process_exit_code == 0 and result.error is None
    assert result.environment["cleanup"]["status"] == "retained"
    target = Path(result.environment["root"])
    assert (target / "artifact.txt").read_text() == "runtime committed artifact"
    assert git(target, "status", "--porcelain=v1") == ""
    assert not (git_project / "artifact.txt").exists()


def test_unrelated_source_head_change_does_not_block_clean_unchanged_tree(tmp_path, git_project):
    initial_head = git(git_project, "rev-parse", "HEAD")
    plan = WorktreeEnvironment(tmp_path / "isolated", remove_clean=True).prepare(
        [sys.executable, "-c", "pass"], git_project,
    )
    commit(git_project)
    assert git(git_project, "rev-parse", "HEAD") != initial_head
    target = plan.cwd
    assert git(target, "rev-parse", "HEAD") == initial_head
    assert plan.close()["cleanup"]["status"] == "removed_clean_worktree"
    assert not target.exists()
