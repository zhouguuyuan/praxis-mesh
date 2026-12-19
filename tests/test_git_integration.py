"""只在隔离临时仓库验证 Git，不提交本源码仓库，不调用模型。"""
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

from praxismesh.sdk import Platform
from praxismesh.git_integration import GitError
from praxismesh.cli import dispatch, parser


def git(root, *args, input=None):
    return subprocess.check_output(["git", "-C", str(root), *args], input=input).decode().strip()


@pytest.fixture
def project(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(home / "config"))
    # 不读取调用者的身份、签名或全局 Git 配置。
    for key in list(os.environ):
        if key.startswith("GIT_"):
            monkeypatch.delenv(key)
    root = tmp_path / "project"
    root.mkdir()
    git(root, "init", "-q", "-b", "main")
    git(root, "config", "user.name", "Fixture Tester")
    git(root, "config", "user.email", "fixture@example.invalid")
    (root / "base.txt").write_text("baseline\n")
    git(root, "add", "base.txt")
    git(root, "commit", "-qm", "fixture baseline")
    with Platform(tmp_path / "state") as api:
        workspace = api.workspaces.attach(root)
        yield api, workspace, root


def task(api, workspace, root, *, accepted=True):
    result = api.tasks.create(workspace.id, "produce artifact", acceptance=["artifact checked"])
    def produce():
        (root / "result.txt").write_text("generated\n")
        assert (root / "result.txt").read_text() == "generated\n"
        return {"artifact": "result.txt", "verified": True}
    api.program(result.id, "fixture_artifact", produce)
    if accepted:
        api.complete_task(result.id, {"artifact checked": "read back exact generated content"})
    return result


def test_preview_then_snapshot_preserves_head_index_and_other_work(project):
    api, workspace, root = project
    source = task(api, workspace, root)
    (root / "base.txt").write_text("user staged\n")
    git(root, "add", "base.txt")
    (root / "base.txt").write_text("user unstaged\n")
    (root / "private-untracked.txt").write_text("unselected\n")
    head, index = git(root, "rev-parse", "HEAD"), (root / ".git/index").read_bytes()
    count = git(root, "count-objects", "-v")
    service = api.git(workspace.id)
    preview = service.snapshot(source.id, ["result.txt"])
    assert preview["dry_run"] and preview["commit"] is None
    assert git(root, "count-objects", "-v") == count
    result = service.snapshot(source.id, ["result.txt"], apply=True)
    assert result["status"] == "created"
    assert git(root, "show", result["commit"] + ":result.txt") == "generated"
    assert git(root, "show", result["commit"] + ":base.txt") == "baseline"
    assert "private-untracked.txt" not in git(root, "ls-tree", "-r", "--name-only", result["commit"])
    assert git(root, "rev-parse", "HEAD") == head
    assert (root / ".git/index").read_bytes() == index
    assert (root / "base.txt").read_text() == "user unstaged\n"
    assert service.snapshot(source.id, ["result.txt"], apply=True)["status"] == "existing"
    public = api.events(workspace.id)
    private = api.events(workspace.id, task_id=source.id)
    assert not any(e["kind"].startswith("git.") for e in public)
    assert any(e["kind"] == "git.snapshot_created" for e in private)


def test_native_success_is_not_acceptance(project):
    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    count = git(root, "count-objects", "-v")
    assert api.tasks.get(source.id).status == "awaiting_acceptance"
    with pytest.raises(GitError, match="实际验收"):
        api.git(workspace.id).snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "count-objects", "-v") == count


@pytest.mark.parametrize("name", ["../escape", "/etc/passwd", ".git/config", ".env", "credentials.json", "secret.key", "a/../base.txt", "base.txt/"])
def test_unsafe_paths_never_write_git(project, name):
    api, workspace, root = project
    source = task(api, workspace, root)
    count = git(root, "count-objects", "-v")
    with pytest.raises((GitError, OSError)):
        api.git(workspace.id).snapshot(source.id, [name], apply=True)
    assert git(root, "count-objects", "-v") == count


@pytest.mark.parametrize("directory", [False, True])
def test_symlink_cannot_read_outside_workspace(project, tmp_path, directory):
    api, workspace, root = project
    source = task(api, workspace, root)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "file.txt").write_text("not workspace data")
    (root / "link").symlink_to(outside if directory else outside / "file.txt")
    with pytest.raises((GitError, OSError)):
        api.git(workspace.id).snapshot(source.id, ["link/file.txt" if directory else "link"], apply=True)
    assert git(root, "for-each-ref", "refs/praxismesh/tasks") == ""


def test_literal_paths_deletion_modes_and_raw_bytes_without_filters(project):
    api, workspace, root = project
    source = task(api, workspace, root)
    (root / "base.txt").unlink()
    name = ":(glob)*成果.txt"
    (root / name).write_bytes(b"raw\r\n")
    (root / name).chmod(0o755)
    (root / ".gitattributes").write_text("* filter=untrusted\n")
    marker = root / "filter-ran"
    git(root, "config", "filter.untrusted.clean", f"touch {marker}")
    result = api.git(workspace.id).snapshot(source.id, ["base.txt", name], apply=True)
    assert "base.txt" not in git(root, "ls-tree", "-r", "--name-only", result["commit"])
    body = subprocess.check_output(["git", "-C", str(root), "show", result["commit"] + ":" + name])
    assert body == b"raw\r\n"
    assert "100755" in git(root, "ls-tree", "-r", result["commit"])
    assert not marker.exists()


def test_existing_snapshot_is_never_overwritten(project):
    api, workspace, root = project
    source = task(api, workspace, root)
    service = api.git(workspace.id)
    first = service.snapshot(source.id, ["result.txt"], apply=True)
    (root / "result.txt").write_text("changed after acceptance")
    with pytest.raises(GitError, match="不会覆盖"):
        service.snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "rev-parse", first["ref"]) == first["commit"]
    assert any(e["kind"] == "git.snapshot_failed" for e in api.events(workspace.id, task_id=source.id))


def test_real_head_trigger_uses_existing_automation_deduplication(project):
    api, workspace, root = project
    scheduler = api.automation()
    scheduler.create_job("git-build", workspace_id=workspace.id, callback="project_scan", trigger="git")
    service = api.git(workspace.id)
    with pytest.raises(ValueError, match="禁用"):
        service.trigger("git-build")
    scheduler.set_enabled("git-build", True)
    first = service.trigger("git-build")
    second = service.trigger("git-build")
    assert first["id"] == second["id"]
    assert first["payload"]["change_id"] == git(root, "rev-parse", "HEAD")
    assert len(scheduler.triggers("git-build")) == 1


def test_cli_auto_git_completes_real_program_then_creates_snapshot(project, tmp_path):
    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    evidence = tmp_path / "evidence.json"
    evidence.write_text('{"artifact checked":"exact fixture content read back"}')
    args = parser().parse_args(["task", "complete", source.id, "--evidence", str(evidence), "--git-path", "result.txt"])
    result = dispatch(args, api)
    assert result["task"].status == "succeeded"
    assert git(root, "show", result["git"]["ref"] + ":result.txt") == "generated"
    status = dispatch(parser().parse_args(["git", "status", workspace.id]), api)
    assert status["tracked_clean"] and status["untracked"] == "not_enumerated"
    preview = dispatch(parser().parse_args(["git", "snapshot", source.id, "--path", "result.txt"]), api)
    assert preview["dry_run"]


@pytest.mark.parametrize("object_format", ["sha1", "sha256"])
def test_unborn_repository_has_a_root_snapshot_without_moving_head(project, tmp_path, object_format):
    api, _, _ = project
    root = tmp_path / ("unborn-" + object_format)
    root.mkdir()
    git(root, "init", "-q", "-b", "main", "--object-format=" + object_format)
    git(root, "config", "user.name", "Fixture Tester")
    git(root, "config", "user.email", "fixture@example.invalid")
    workspace = api.workspaces.attach(root)
    source = task(api, workspace, root)
    result = api.git(workspace.id).snapshot(source.id, ["result.txt"], apply=True)
    assert result["base"] is None
    assert git(root, "show", result["ref"] + ":result.txt") == "generated"
    assert api.git(workspace.id).status()["head"] is None
    assert not (root / ".git/index").exists()
    assert api.git(workspace.id).snapshot(source.id, ["result.txt"], apply=True)["status"] == "existing"


def test_native_ref_gate_is_not_bypassed_and_error_is_persistent(project):
    api, workspace, root = project
    source = task(api, workspace, root)
    hook = root / ".git/hooks/reference-transaction"
    hook.write_text('#!/bin/sh\nif [ "$1" = prepared ]; then exit 1; fi\nexit 0\n')
    hook.chmod(0o755)
    head = git(root, "rev-parse", "HEAD")
    with pytest.raises(GitError, match="不自动重试"):
        api.git(workspace.id).snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "rev-parse", "HEAD") == head
    assert git(root, "for-each-ref", "refs/praxismesh/tasks") == ""
    failure = [e for e in api.events(workspace.id, task_id=source.id) if e["kind"] == "git.snapshot_failed"][-1]
    assert failure["payload"]["operation"] == "update-ref"
    assert failure["payload"]["exit_code"] != 0
    assert failure["payload"]["ref_publication"] == "unknown"


def test_author_failure_does_not_undo_actual_task_acceptance(project):
    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    git(root, "config", "--unset", "user.email")
    with pytest.raises(GitError, match="任务已验收"):
        api.complete_with_git(source.id, {"artifact checked": "checked fixture"}, paths=["result.txt"])
    assert api.tasks.get(source.id).status == "succeeded"
    assert git(root, "for-each-ref", "refs/praxismesh/tasks") == ""
    failure = [e for e in api.events(workspace.id, task_id=source.id) if e["kind"] == "git.snapshot_failed"][-1]
    assert failure["payload"]["operation"] == "commit-tree"
    assert failure["payload"]["ref_publication"] == "not_attempted"


def test_ref_publication_uses_compare_and_swap(project, monkeypatch):
    api, workspace, root = project
    source = task(api, workspace, root)
    service = api.git(workspace.id)
    original = service._git
    other = git(root, "rev-parse", "HEAD")
    def race(*args, **kwargs):
        if args[0] == "update-ref":
            git(root, "update-ref", args[1], other)
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "_git", race)
    with pytest.raises(GitError, match="不自动重试"):
        service.snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "rev-parse", f"refs/praxismesh/tasks/{source.id}") == other


@pytest.mark.parametrize("database_read_only", [False, True])
def test_snapshot_event_failure_reports_already_published_ref(project, monkeypatch, database_read_only):
    api, workspace, root = project
    source = task(api, workspace, root)
    service = api.git(workspace.id)
    original = service._event
    def fail_created(kind, *args):
        if kind == "git.snapshot_created":
            if database_read_only:
                api.store.connection.execute("PRAGMA query_only=ON")
            else:
                raise OSError("fixture database write failure")
        return original(kind, *args)
    monkeypatch.setattr(service, "_event", fail_created)
    with pytest.raises(GitError, match="ref 已创建") as failure:
        service.snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "show", f"refs/praxismesh/tasks/{source.id}:result.txt") == "generated"
    events = [e for e in api.events(workspace.id, task_id=source.id) if e["kind"] == "git.snapshot_failed"]
    if database_read_only:
        assert "失败事件也未保存" in str(failure.value)
        assert not events
        api.store.connection.execute("PRAGMA query_only=OFF")
    else:
        assert events[-1]["payload"]["published_commit"] == git(root, "rev-parse", f"refs/praxismesh/tasks/{source.id}")


def test_auto_git_retry_returns_original_snapshot_and_binds_paths(project):
    from praxismesh.commands import CommandConflict

    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    evidence = {'artifact checked': 'checked fixture'}
    first = api.complete_with_git(source.id, evidence, paths=['result.txt'], idempotency_key='archive')
    (root / 'result.txt').write_text('later edits')
    assert api.complete_with_git(source.id, evidence, paths=['result.txt'], idempotency_key='archive') == first
    with pytest.raises(CommandConflict):
        api.complete_with_git(source.id, evidence, paths=['other.txt'], idempotency_key='archive')
    assert git(root, 'rev-parse', first['git']['ref']) == first['git']['commit']


def test_auto_git_keeps_acceptance_fact_when_database_becomes_read_only(project, monkeypatch):
    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    original = api.complete_task
    def accept_then_read_only(*args):
        accepted = original(*args)
        api.store.connection.execute("PRAGMA query_only=ON")
        return accepted
    monkeypatch.setattr(api, "complete_task", accept_then_read_only)
    with pytest.raises(GitError, match="任务已验收"):
        api.complete_with_git(source.id, {"artifact checked": "checked fixture"}, paths=["result.txt"])
    assert api.tasks.get(source.id).status == "succeeded"
    assert git(root, "for-each-ref", "refs/praxismesh/tasks") == ""
    api.store.connection.execute("PRAGMA query_only=OFF")


def test_file_size_budget_is_not_silently_truncated(project):
    api, workspace, root = project
    source = task(api, workspace, root)
    (root / "result.txt").write_bytes(b"x" * (2 * 1024 * 1024 + 1))
    count = git(root, "count-objects", "-v")
    with pytest.raises(GitError, match="单文件上限"):
        api.git(workspace.id).snapshot(source.id, ["result.txt"], apply=True)
    assert git(root, "count-objects", "-v") == count


def test_root_cli_separate_process_uses_persisted_task_without_optional_dependencies(project, tmp_path):
    api, workspace, root = project
    source = task(api, workspace, root)
    entry = Path(__file__).resolve().parents[1] / "scripts" / "praxismesh"
    command = [sys.executable, "-I", "-S", str(entry), "--data-home", str(api.store.home),
               "git", "snapshot", source.id, "--path", "result.txt", "--apply"]
    result = subprocess.run(command, cwd=tmp_path, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr
    receipt = json.loads(result.stdout)
    assert receipt["status"] == "created"
    assert git(root, "show", receipt["ref"] + ":result.txt") == "generated"
    assert git(root, "show", "HEAD:base.txt") == "baseline"


def test_no_git_by_default_on_task_completion(project):
    api, workspace, root = project
    source = task(api, workspace, root, accepted=False)
    api.complete_task(source.id, {"artifact checked": "read back"})
    assert git(root, "for-each-ref", "refs/praxismesh/tasks") == ""
