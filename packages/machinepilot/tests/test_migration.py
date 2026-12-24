import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from machinepilot.config import ConfigError, atomic_json, read_json
from machinepilot.layout import Layout, launch_argv
from machinepilot.migration import Migrator
from machinepilot.process import run_process

ROOT = Path(__file__).resolve().parents[1]


def local_git(path, *args):
    result = run_process(["git", "-C", str(path), *args])
    assert result["returncode"] == 0, result
    return result["stdout"].strip()


@pytest.fixture
def fixture_migration(tmp_path, monkeypatch):
    user = tmp_path / "user"
    tc = tmp_path / "T-C"
    tg = tmp_path / "T-G"
    units = user / ".config/systemd/user"
    units.mkdir(parents=True)
    (user / ".local/bin").mkdir(parents=True)
    (tc / "config").mkdir(parents=True)
    (tc / "state").mkdir()
    (tg / "integration").mkdir(parents=True)
    (tc / "tc.py").write_text("# original\n")
    (tg / "integration/git-steward").write_text("# original\n")
    (user / ".local/bin/t-c").symlink_to(tc / "tc.py")
    (user / ".local/bin/git-steward").symlink_to(tg / "integration/git-steward")
    atomic_json(tc / "config/registry.local.json", {"version": 1, "policies": [{"id": "system", "name": "system", "kind": "system", "enabled": False, "action": "journal"}]})
    atomic_json(tc / "state/results.json", {"latest": {}, "history": [], "last_apply": {"system": 123}, "enabled_since": {"system": 100}})
    atomic_json(tc / "state/deployment-rollback.json", {"previous": {"t-c-cleanup.service": None}, "legacy_timers": {}})
    config = user / ".config/git-steward"
    config.mkdir()
    atomic_json(config / "policy.json", {"paused": True, "scan_interval_hours": 6, "max_repositories_per_run": 2,
                                        "repositories": [{"id": "owner/repo", "mode": "disabled", "source": "/example"}]})
    state = user / ".local/state/git-steward"
    state.mkdir(parents=True)
    atomic_json(state / "local-cost-day.json", {"known_usd": 4, "unknown_calls": 2})
    atomic_json(state / "repos/owner/repo/remote-scan.json", {"draft": str(state / "repos/owner/repo/scan-drafts/pending"), "issue": 3, "filing_intent": "unchanged marker"})
    (config / "baton.toml").write_text("# original generated config\n")
    atomic_json(state / "repos/owner/repo/local-permission-block.json", {"reason": "permission_denied"})
    for name in ("t-c-cleanup.timer", "t-c-cleanup.service", "t-c-web.service", "git-steward.timer"):
        (units / name).write_text("# Managed by T-C\n[Unit]\nDescription=fixture\n")
    (units / "git-steward.service").write_text("[Service]\nWorkingDirectory=/old\nExecStartPre=/old init\nExecStart=/old run\nReadWritePaths=/old\nMemoryMax=2G\n")
    layout = Layout.resolve(tmp_path / "control")
    layout.git_python.parent.mkdir(parents=True)
    layout.git_python.symlink_to(sys.executable)
    states = {name: {"ActiveState": "active" if name.endswith(".timer") or name == "t-c-web.service" else "inactive",
                     "UnitFileState": "enabled" if name.endswith(".timer") or name == "t-c-web.service" else "static"} for name in (p.name for p in units.iterdir())}
    calls = []
    def runner(argv, **kwargs):
        calls.append(list(argv))
        if argv[0] == "git":
            return run_process(argv, **kwargs)
        if argv[0] == "/usr/bin/systemctl":
            action = argv[2]
            if action == "show":
                data = states.get(argv[3], {"ActiveState": "inactive", "UnitFileState": "disabled"})
                return {"returncode": 0, "stdout": "\n".join(key + "=" + value for key, value in data.items()), "stderr": ""}
            if action in {"enable", "disable", "stop"}:
                name = argv[-1]
                states[name] = {"ActiveState": "active" if action == "enable" else "inactive", "UnitFileState": "enabled" if action == "enable" else "disabled"}
        return {"returncode": 0, "stdout": "{}", "stderr": ""}
    migration = Migrator(layout, tc, tg, user_root=user, runner=runner)
    monkeypatch.setattr(migration, "_refresh_git", lambda: None)
    monkeypatch.setattr(migration, "_web_health", lambda: None)
    return migration, states, calls


def test_full_migration_and_rollback_preserve_facts(fixture_migration):
    migration, states, calls = fixture_migration
    layout = migration.layout
    assert migration.preview()["clean_policies"] == 1
    before_policy = read_json(migration.user_root / ".config/git-steward/policy.json")
    assert migration.apply()["status"] == "success"
    assert read_json(layout.git_config / "policy.json") == before_policy
    assert read_json(layout.clean_state / "results.json")["last_apply"]["system"] == 123
    assert read_json(layout.git_state / "local-cost-day.json")["known_usd"] == 4
    assert (layout.git_state / "repos/owner/repo/local-permission-block.json").exists()
    receipt = read_json(layout.git_state / "repos/owner/repo/remote-scan.json")
    assert receipt["draft"].startswith(str(layout.git_state))
    assert receipt["issue"] == 3 and receipt["filing_intent"] == "unchanged marker"
    assert states["git-steward.timer"]["ActiveState"] == "inactive"
    assert states["mach-git.timer"]["ActiveState"] == "active"
    assert "mach.py" in (migration.units / "mach-git.service").read_text()
    assert str(migration.tg_root) not in (migration.units / "mach-git.service").read_text()
    assert not (migration.bins / "t-c").is_symlink()
    assert migration.apply()["already_migrated"] is True
    assert migration.rollback()["status"] == "success"
    assert (migration.bins / "t-c").is_symlink()
    assert not layout.git_state.exists()
    assert read_json(migration.user_root / ".config/git-steward/policy.json") == before_policy
    assert states["git-steward.timer"]["ActiveState"] == "active"
    assert migration.rollback()["already_rolled_back"] is True
    old_state = migration.user_root / ".local/state/git-steward"
    assert read_json(old_state / "repos/owner/repo/remote-scan.json")["draft"].startswith(str(old_state))
    assert (migration.user_root / ".config/git-steward/baton.toml").read_text() == "# original generated config\n"
    assert migration.apply()["status"] == "success"


def test_real_git_service_unit_syntax(fixture_migration):
    migration, _, _ = fixture_migration
    migration.apply()
    result = run_process(["/usr/bin/systemd-analyze", "--user", "verify", str(migration.units / "mach-git.service")])
    assert result["returncode"] == 0, result


def test_worktree_repair_preserves_dirty_candidate(fixture_migration):
    migration, states, calls = fixture_migration
    old_state = migration.user_root / ".local/state/git-steward"
    clone = old_state / "clones/owner/repo"
    clone.mkdir(parents=True)
    local_git(clone, "init", "-q")
    (clone / "file.txt").write_text("committed")
    local_git(clone, "add", ".")
    local_git(clone, "-c", "user.name=Fixture", "-c", "user.email=test@localhost", "commit", "-qm", "base")
    worktree = old_state / "worktrees/owner/repo/task"
    worktree.parent.mkdir(parents=True)
    local_git(clone, "worktree", "add", "-b", "task", str(worktree))
    (worktree / "file.txt").write_text("unfinished work")
    migration.apply()
    moved = migration.layout.git_state / "worktrees/owner/repo/task"
    assert local_git(moved, "rev-parse", "--show-toplevel") == str(moved)
    assert (moved / "file.txt").read_text() == "unfinished work"
    migration.rollback()
    assert local_git(worktree, "rev-parse", "--show-toplevel") == str(worktree)
    assert (worktree / "file.txt").read_text() == "unfinished work"


def test_conflict_does_not_stop_existing_jobs(fixture_migration):
    migration, states, calls = fixture_migration
    migration.layout.clean_state.mkdir(parents=True)
    with pytest.raises(ConfigError, match="目标已存在"):
        migration.apply()
    assert not any(call[0] == "/usr/bin/systemctl" and "disable" in call for call in calls)


def test_failure_restores_old_paths_and_scheduling(fixture_migration, monkeypatch):
    migration, states, calls = fixture_migration
    def fail():
        raise RuntimeError("fixture config failure")
    monkeypatch.setattr(migration, "_refresh_git", fail)
    with pytest.raises(RuntimeError, match="fixture config failure"):
        migration.apply()
    assert read_json(migration.layout.migration)["status"] == "rolled_back"
    assert (migration.tc_root / "state/results.json").exists()
    assert (migration.user_root / ".local/state/git-steward/local-cost-day.json").exists()
    assert states["git-steward.timer"]["ActiveState"] == "active"


def test_lock_conflict_never_kills_business(fixture_migration):
    import fcntl
    migration, states, calls = fixture_migration
    path = migration.tc_root / "state/run.lock"
    with path.open("w") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        with pytest.raises(RuntimeError, match="持锁"):
            migration.apply()
    assert all("kill" not in command for command in calls)
    assert (migration.tc_root / "state/results.json").exists()


def test_changed_unit_blocks_rollback_before_moving_state(fixture_migration):
    migration, _, _ = fixture_migration
    migration.apply()
    unit = migration.units / "mach-git.timer"
    unit.write_text("# independently replaced\n")
    with pytest.raises(RuntimeError, match="归属或内容"):
        migration.rollback()
    assert migration.layout.git_state.exists()
    assert unit.read_text() == "# independently replaced\n"


def test_managed_git_cannot_join_simplified_queue(tmp_path):
    layout = Layout.resolve(tmp_path / "control")
    repo = tmp_path / "repo"
    repo.mkdir()
    local_git(repo, "init", "-q")
    atomic_json(layout.git_config / "policy.json", {"paused": True, "repositories": [{"id": "owner/repo", "source": str(repo), "mode": "disabled"}]})
    result = subprocess.run(launch_argv("resource", "add", "git", "duplicate", str(repo), home=layout.paths.home), text=True, capture_output=True)
    assert result.returncode == 1
    assert "第二条队列" in result.stdout


def test_clean_cli_and_namespaced_resource_view(tmp_path):
    layout = Layout.resolve(tmp_path / "control")
    atomic_json(layout.clean_config, {"version": 1, "policies": [{"id": "system", "name": "system", "kind": "system", "enabled": False, "action": "journal"}]})
    result = subprocess.run(launch_argv("clean", "list", home=layout.paths.home), text=True, capture_output=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["policies"][0]["id"] == "system"
    views = subprocess.run(launch_argv("resource", "list", home=layout.paths.home), text=True, capture_output=True)
    assert json.loads(views.stdout)["resources"][0]["id"] == "clean:system"
