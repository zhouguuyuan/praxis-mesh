"""仅临时客户端根；真实配置写入和 Hook stdin，不修改用户安装或调用模型。"""
import json
import shlex
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from praxismesh import client_install as integration


def layout(root, client="claude-code", scope="user"):
    base = root / (".claude" if client == "claude-code" else ".agents")
    return (base / "skills/praxismesh/SKILL.md",
            base / ("settings.json" if scope == "user" else "settings.local.json"),
            base / ".praxismesh-integration.json")


def call(root, action="install", **kwargs):
    return integration.manage(action, client=kwargs.pop("client", "claude-code"),
                              client_home=root, data_home=kwargs.pop("data_home", root / "state"), **kwargs)


def seed(root, value):
    path = root / ".claude/settings.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value))
    return path


def test_discovered_skills_share_targets_and_preserve_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    settings = seed(tmp_path, {"model": "untouched"})
    original = settings.read_bytes()
    discover = integration.install_discovered_skills
    state = tmp_path / "state"
    assert discover(["acp"], state) == []
    shared = discover(["dsh"], state)
    assert len(shared) == 2 and all(r["status"] == "installed" for r in shared)
    assert not layout(tmp_path)[0].exists()
    rows = discover(["claude-code", "codex", "dsh", "opencode"], state)
    assert [r["status"] for r in rows] == ["installed", "installed", "unchanged", "unchanged"]
    for base in (".claude", ".agents"):
        for name in ("praxismesh", "praxismesh-skills"):
            content = (tmp_path / base / "skills" / name / "SKILL.md").read_text()
            assert f"name: {name}\n" in content and str(state) in content
    assert settings.read_bytes() == original
    assert not call(tmp_path, "status")["hook_registered"]
    assert call(tmp_path, "uninstall", apply=True)["status"] == "removed"
    assert settings.read_bytes() == original


def test_auto_skill_upgrade_to_explicit_hook_and_conflicts(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    discover = integration.install_discovered_skills
    state = tmp_path / "state"
    skill, settings, _ = layout(tmp_path)
    discover(["claude-code"], state)
    assert not settings.exists()
    assert call(tmp_path, apply=True)["hook_registered"]
    original = settings.read_bytes()
    assert discover(["claude-code"], state)[0]["status"] == "unchanged"
    assert settings.read_bytes() == original
    assert all(r["status"] == "conflict" for r in discover(["claude-code"], tmp_path / "other"))
    skill.write_text("用户修改")
    assert discover(["claude-code"], state)[0]["status"] == "conflict"
    assert skill.read_text() == "用户修改" and settings.read_bytes() == original


def test_plan_and_status_have_no_files_or_database(tmp_path):
    assert call(tmp_path)["status"] == "planned"
    assert call(tmp_path, "plan", apply=True)["status"] == "planned"
    assert call(tmp_path, "status")["status"] == "absent"
    assert list(tmp_path.iterdir()) == []


def test_install_upgrade_and_uninstall_preserve_unknown_configuration(tmp_path):
    original = {"model": "unchanged", "env": {"OTHER": "value"}, "permissions": {"deny": ["Bash(rm *)"]},
                "hooks": {"SessionStart": [{"matcher": "resume", "hooks": [{"type": "command", "command": "my-hook"}]}],
                          "Stop": [{"hooks": [{"type": "command", "command": "my-stop"}]}]}}
    settings = seed(tmp_path, original)
    before = settings.read_bytes()
    result = call(tmp_path, apply=True)
    assert result["status"] == "installed" and result["hook_registered"]
    assert result["activation"] == "next_session" and result["client_loaded"] == "unverified"
    assert len(result["settings_backups"]) == 1
    backup = Path(result["settings_backups"][0])
    assert backup.read_bytes() == before and backup.stat().st_mode & 0o777 == 0o600
    installed = settings.read_bytes()
    skill, _, receipt = layout(tmp_path)
    assert "{{command}}" not in skill.read_text() and receipt.is_file()
    assert call(tmp_path, apply=True)["status"] == "unchanged"
    assert settings.read_bytes() == installed
    value = json.loads(installed)
    # 同组加入用户自有 Hook，卸载也不能整组删掉。
    extra = {"type": "command", "command": "later-user-hook"}
    value["hooks"]["SessionStart"][-1]["hooks"].append(extra)
    value["env"]["LATER"] = "preserve"
    settings.write_text(json.dumps(value))
    assert call(tmp_path, "uninstall")["status"] == "planned"
    assert skill.exists()
    assert call(tmp_path, "uninstall", apply=True)["status"] == "removed"
    final = json.loads(settings.read_text())
    assert final["model"] == original["model"] and final["permissions"] == original["permissions"]
    assert final["env"] == original["env"] | {"LATER": "preserve"}
    assert final["hooks"]["Stop"] == original["hooks"]["Stop"]
    assert final["hooks"]["SessionStart"] == original["hooks"]["SessionStart"] + [{"hooks": [extra]}]
    assert not skill.exists() and not receipt.exists() and backup.exists()
    assert call(tmp_path, "uninstall", apply=True)["status"] == "absent"


@pytest.mark.parametrize("action", ["install", "uninstall"])
def test_modified_skill_is_never_overwritten_or_deleted(tmp_path, action):
    call(tmp_path, apply=True)
    skill, settings, receipt = layout(tmp_path)
    skill.write_text("user changes")
    before = settings.read_bytes(), receipt.read_bytes()
    result = call(tmp_path, action, apply=True)
    assert result["status"] == "conflict"
    assert skill.read_text() == "user changes"
    assert (settings.read_bytes(), receipt.read_bytes()) == before


def test_unknown_skill_and_different_instance_binding_conflict(tmp_path):
    skill, _, _ = layout(tmp_path)
    skill.parent.mkdir(parents=True)
    skill.write_text("user source")
    assert call(tmp_path, apply=True)["status"] == "conflict"
    skill.unlink()
    assert call(tmp_path, apply=True)["status"] == "installed"
    before = skill.read_bytes()
    result = call(tmp_path, data_home=tmp_path / "other-instance", apply=True)
    assert result["status"] == "conflict" and skill.read_bytes() == before
    assert not (tmp_path / "other-instance").exists()


@pytest.mark.parametrize("settings", [
    {"hooks": {"SessionStart": [{"hooks": [{"type": "command", "command": "python -m praxismesh hook --client claude-code"}]}]}},
    {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "python /old/AgentOS/agentos --home /old hook --event PreToolUse"}]}]}},
    {"enabledPlugins": {"praxismesh@local": True}},
    {"disableAllHooks": True},
    {"allowManagedHooksOnly": True},
    {"hooks": {"Stop": "not-a-list"}},
])
def test_existing_conflicting_or_invalid_hooks_preserved(tmp_path, settings):
    path = seed(tmp_path, settings)
    before = path.read_bytes()
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert path.read_bytes() == before
    assert not layout(tmp_path)[0].exists() and not layout(tmp_path)[2].exists()


def test_duplicate_json_keys_rejected_without_data_loss(tmp_path):
    settings = seed(tmp_path, {})
    settings.write_text('{"env":{"A":"first"},"env":{"B":"second"}}')
    before = settings.read_bytes()
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert settings.read_bytes() == before


@pytest.mark.parametrize("change", ["missing", "modified", "duplicate", "matcher"])
def test_owned_hook_drift_is_not_silently_repaired(tmp_path, change):
    call(tmp_path, apply=True)
    _, settings, _ = layout(tmp_path)
    value = json.loads(settings.read_text())
    group = value["hooks"]["SessionStart"][0]
    if change == "missing":
        value.pop("hooks")
    elif change == "modified":
        group["hooks"][0]["timeout"] = 99
    elif change == "matcher":
        group["matcher"] = "resume"
    else:
        group["hooks"].append(dict(group["hooks"][0]))
    settings.write_text(json.dumps(value))
    before = settings.read_bytes()
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert call(tmp_path, "uninstall", apply=True)["status"] == "conflict"
    assert settings.read_bytes() == before


def test_project_scope_preserves_shared_settings_and_detects_duplicate(tmp_path):
    shared = seed(tmp_path, {"permissions": {"deny": ["Read(secrets)"]}})
    before = shared.read_bytes()
    assert call(tmp_path, scope="project", apply=True)["status"] == "installed"
    assert shared.read_bytes() == before
    assert layout(tmp_path, scope="project")[1].is_file()
    assert call(tmp_path, scope="project", apply=True)["status"] == "unchanged"
    assert call(tmp_path, scope="user", apply=True)["status"] == "conflict"


def test_codex_gets_portable_skill_without_invented_hooks(tmp_path):
    seed(tmp_path, {"model": "other-client"})
    original = (tmp_path / ".claude/settings.json").read_bytes()
    result = call(tmp_path, client="codex", apply=True)
    assert result["status"] == "installed" and not result["hook_registered"]
    assert result["hook_support"] == "not_supported"
    skill, settings, _ = layout(tmp_path, "codex")
    assert skill.is_file() and not settings.exists()
    assert (tmp_path / ".claude/settings.json").read_bytes() == original
    assert call(tmp_path, "uninstall", client="codex", apply=True)["status"] == "removed"


def test_symlink_configuration_or_skill_parent_is_rejected(tmp_path):
    outside = tmp_path / "outside"
    outside.write_text("{}")
    base = tmp_path / ".claude"
    base.mkdir()
    (base / "settings.json").symlink_to(outside)
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert outside.read_text() == "{}"
    (base / "settings.json").unlink()
    (base / "skills").symlink_to(tmp_path, target_is_directory=True)
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert not (tmp_path / "praxismesh").exists()


def test_late_write_failure_restores_prior_files(tmp_path, monkeypatch):
    settings = seed(tmp_path, {"permissions": {"ask": ["Bash(*)"]}})
    before = settings.read_bytes()
    real = integration.os.replace
    def fail_receipt(source, target):
        if Path(target).name == ".praxismesh-integration.json":
            raise OSError("synthetic receipt write failure")
        return real(source, target)
    monkeypatch.setattr(integration.os, "replace", fail_receipt)
    result = call(tmp_path, apply=True)
    assert result["status"] == "conflict"
    assert settings.read_bytes() == before and not layout(tmp_path)[0].exists()
    assert not layout(tmp_path)[2].exists()


def test_final_write_rechecks_external_drift(tmp_path, monkeypatch):
    path = seed(tmp_path, {"env": {"ORIGINAL": "keep"}})
    real = integration.os.fsync
    changed = False
    def concurrent_write(fd):
        nonlocal changed
        real(fd)
        if not changed:
            changed = True
            path.write_text('{"env":{"USER":"new"}}')
    monkeypatch.setattr(integration.os, "fsync", concurrent_write)
    # 直接触发最终替换边界，不伪造任意全文件系统事务。
    with pytest.raises(ValueError, match="漂移"):
        integration._replace(path, path.read_bytes(), b"{}")
    assert json.loads(path.read_text()) == {"env": {"USER": "new"}}


def test_real_cli_hook_uses_exact_instance_and_quoted_paths(tmp_path):
    client = tmp_path / "client space 'quoted'"
    client.mkdir()
    state = tmp_path / "instance space 'state'"
    result = call(client, data_home=state, apply=True)
    assert result["status"] == "installed"
    settings = json.loads(layout(client)[1].read_text())
    command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
    args = shlex.split(command)
    assert args[:4] == [sys.executable, "-I", "-m", "praxismesh"]
    assert args[4:6] == ["--data-home", str(state)]
    workspace = tmp_path / "real-project"
    workspace.mkdir()
    # 使用实际包模块入口，-I 与正式安装相同；源码测试通过受控 sys.path 引导。
    root = str(Path(__file__).resolve().parents[1])
    script = "import sys;sys.path.insert(0,sys.argv.pop(1));from praxismesh.cli import main;raise SystemExit(main())"
    actual = [args[0], "-I", "-c", script, root, *args[4:]]
    run = subprocess.run(actual, input=json.dumps({"cwd": str(workspace)}), text=True,
                         capture_output=True, cwd=tmp_path, timeout=20, check=False)
    assert run.returncode == 0, run.stderr
    output = json.loads(run.stdout)
    assert output["hookSpecificOutput"]["hookEventName"] == "SessionStart"
    from praxismesh.sdk import Platform
    with Platform(state) as platform:
        registered = platform.workspaces.list()
        assert len(registered) == 1 and Path(registered[0].root) == workspace
    assert not (client / "state").exists()


def test_concurrent_installer_finishing_before_lock_is_unchanged(tmp_path, monkeypatch):
    real_lock = integration._lock

    @contextmanager
    def another_install_finishes(base):
        monkeypatch.setattr(integration, "_lock", real_lock)
        assert call(tmp_path, apply=True)["status"] == "installed"
        with real_lock(base):
            yield

    monkeypatch.setattr(integration, "_lock", another_install_finishes)
    assert call(tmp_path, apply=True)["status"] == "unchanged"
    groups = json.loads(layout(tmp_path)[1].read_text())["hooks"]["SessionStart"]
    assert len(groups) == 1 and len(groups[0]["hooks"]) == 1


def test_resource_upgrade_and_uninstall_preserve_platform_data(tmp_path, monkeypatch):
    assert call(tmp_path, apply=True)["status"] == "installed"
    resource = tmp_path / "resources"
    (resource / "_client").mkdir(parents=True)
    template = integration.files("praxismesh").joinpath("_client/SKILL.md").read_text()
    (resource / "_client/SKILL.md").write_text(template + "\n升级后的技能说明。\n")
    monkeypatch.setattr(integration, "files", lambda _: resource)
    assert call(tmp_path, apply=True)["status"] == "installed"
    assert "升级后的技能说明" in layout(tmp_path)[0].read_text()
    assert call(tmp_path, apply=True)["status"] == "unchanged"
    state = tmp_path / "state"
    state.mkdir()
    (state / "user-deliverable").write_text("preserve actual delivery")
    assert call(tmp_path, "uninstall", apply=True)["status"] == "removed"
    assert (state / "user-deliverable").read_text() == "preserve actual delivery"


def git(root, *arguments):
    return subprocess.run(["git", "-c", "core.excludesFile=/dev/null", "-C", str(root), *arguments], capture_output=True,
                          text=True, check=True, timeout=10).stdout


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_project_machine_files_and_backups_never_enter_git_candidates(tmp_path, client):
    git(tmp_path, "init", "-q")
    exclude = tmp_path / ".git/info/exclude"
    original = exclude.read_bytes() + b"\n# existing user rule\n/user-generated\n"
    exclude.write_bytes(original)
    if client == "claude-code":
        local = tmp_path / ".claude/settings.local.json"
        local.parent.mkdir()
        local.write_text('{"env":{"SYNTHETIC_SECRET":"not-real"}}')
    result = call(tmp_path, client=client, scope="project", apply=True)
    assert result["status"] == "installed"
    assert exclude.read_bytes().startswith(original)
    for path in [layout(tmp_path, client, "project")[0], layout(tmp_path, client, "project")[2],
                 *map(Path, result["settings_backups"])]:
        git(tmp_path, "check-ignore", str(path))
    other = layout(tmp_path, client)[0].parent.parent / "user-skill/SKILL.md"
    other.parent.mkdir()
    other.write_text("unrelated user skill")
    candidates = git(tmp_path, "status", "--porcelain", "--untracked-files=all")
    assert "user-skill/SKILL.md" in candidates
    assert "praxismesh/SKILL.md" not in candidates and ".praxismesh-" not in candidates
    assert "settings.local.json" not in candidates
    assert call(tmp_path, "uninstall", client=client, scope="project", apply=True)["status"] == "removed"
    candidates = git(tmp_path, "status", "--porcelain", "--untracked-files=all")
    assert ".praxismesh-" not in candidates and "settings.local.json" not in candidates
    assert other.read_text() == "unrelated user skill"


def test_nested_project_ignore_rules_are_literal_and_narrow(tmp_path):
    git(tmp_path, "init", "-q")
    nested = tmp_path / "nested [project]"
    nested.mkdir()
    assert call(nested, scope="project", apply=True)["status"] == "installed"
    git(tmp_path, "check-ignore", str(layout(nested)[0]))
    other = tmp_path / "other/.claude/skills/praxismesh/SKILL.md"
    other.parent.mkdir(parents=True)
    other.write_text("other project source")
    assert "other/.claude/skills/praxismesh/SKILL.md" in git(tmp_path, "status", "--porcelain", "--untracked-files=all")


def test_non_git_project_is_protected_when_git_is_initialized_later(tmp_path):
    assert call(tmp_path, scope="project", apply=True)["status"] == "installed"
    git(tmp_path, "init", "-q")
    candidates = git(tmp_path, "status", "--porcelain", "--untracked-files=all")
    assert "praxismesh/SKILL.md" not in candidates and ".praxismesh-integration" not in candidates
    # 可共享的最小忽略规则没有实例绝对路径或凭据。
    ignore = (tmp_path / ".claude/.gitignore").read_text()
    assert str(tmp_path) not in ignore and "settings.local.json" in ignore
    assert call(tmp_path, scope="project", apply=True)["status"] == "unchanged"
    assert call(tmp_path, "uninstall", scope="project", apply=True)["status"] == "removed"


def test_tracked_machine_configuration_is_refused_before_writing(tmp_path):
    git(tmp_path, "init", "-q")
    settings = tmp_path / ".claude/settings.local.json"
    settings.parent.mkdir()
    settings.write_text('{"env":{"USER_VALUE":"keep"}}')
    git(tmp_path, "add", ".claude/settings.local.json")
    before = settings.read_bytes()
    result = call(tmp_path, scope="project", apply=True)
    assert result["status"] == "conflict" and "Git" in result["conflicts"][0]
    assert settings.read_bytes() == before and not layout(tmp_path)[0].exists()


def test_cli_plan_does_not_open_platform_database(tmp_path, capsys):
    from praxismesh.cli import main
    state = tmp_path / "not-created"
    code = main(["--data-home", str(state), "integration", "plan", "--client", "claude-code",
                 "--client-home", str(tmp_path)])
    assert code == 0 and json.loads(capsys.readouterr().out)["status"] == "planned"
    assert not state.exists() and not (tmp_path / ".claude").exists()
