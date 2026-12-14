"""Local discovery exposes metadata only, without executing or returning Hook commands."""
import json
import os

import pytest

from praxismesh import client_capabilities as capabilities


def save(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")
    return path


def skill(root, client, name, content):
    path = root / client / "skills" / name / "SKILL.md"
    path.parent.mkdir(parents=True)
    path.write_text(content)
    return path


def test_user_project_clients_and_frontmatter(tmp_path):
    home, project = tmp_path / "home", tmp_path / "project"
    skill(home, ".claude", "find-skills", "---\nname: find-skills\ndescription: >\n  Discover skills\n  for tasks\n---\nNever expose this body")
    skill(project, ".agents", "local", "---\nname: 'local-name'\ndescription: \"Project test skill\"\n---\n")
    value = capabilities.discover(user_home=home, project_root=project)
    assert [(s["name"], s["client"], s["scope"]) for s in value["skills"]] == [
        ("find-skills", "claude-code", "user"), ("local-name", "codex", "project")]
    assert value["skills"][0]["description"] == "Discover skills for tasks"
    assert "Never expose" not in json.dumps(value)
    assert value["client_loaded"] == "unverified"
    assert not value["warnings"]


def test_symlink_skill_and_empty_home_have_no_side_effects(tmp_path):
    home = tmp_path / "home"
    assert capabilities.discover(user_home=home)["skills"] == []
    assert not home.exists()
    source = skill(tmp_path / "source", ".agents", "portable", "---\ndescription: linked\n---\n")
    link = home / ".claude/skills/portable"
    link.parent.mkdir(parents=True)
    link.symlink_to(source.parent, target_is_directory=True)
    (link.parent / "AGENTS.md").write_text("Directory notes are not a skill")
    value = capabilities.discover(user_home=home)
    assert value["skills"][0]["description"] == "linked"
    assert not value["warnings"]


def test_settings_and_enabled_plugin_hooks_redact_secrets(tmp_path):
    secret = "SYNTHETIC_SECRET_NEVER_RETURN"
    group = {"matcher": "Bash", "hooks": [{"type": "command", "command": secret},
             {"type": "http", "url": secret, "headers": {"Authorization": secret}}]}
    save(tmp_path / ".claude/settings.json", {"env": {"TOKEN": secret},
         "hooks": {"PreToolUse": [group]}, "enabledPlugins": {"omc@test": True, "disabled@test": False}})
    plugin = tmp_path / "vendor"
    bundled = plugin / "skills/native-skill/SKILL.md"
    bundled.parent.mkdir(parents=True)
    bundled.write_text("---\nname: native-skill\ndescription: Native plugin skill\n---\n")
    save(plugin / "hooks/hooks.json", {"hooks": {"SessionStart": [{"hooks": [{"type": "prompt", "prompt": secret}]}]}})
    save(tmp_path / ".claude/plugins/installed_plugins.json", {"plugins": {
        "omc@test": [{"scope": "user", "installPath": str(plugin)}],
        "disabled@test": [{"scope": "user", "installPath": "/never/read"}]}})
    value = capabilities.discover(user_home=tmp_path)
    assert secret not in json.dumps(value)
    assert [h["event"] for h in value["hooks"]] == ["PreToolUse", "SessionStart"]
    assert value["hooks"][0]["types"] == ["command", "http"]
    assert value["hooks"][1]["scope"] == "plugin:omc@test"
    assert value["skills"][0]["name"] == "native-skill"
    assert value["skills"][0]["scope"] == "plugin:omc@test"


def test_project_disable_overrides_user_plugin_declaration(tmp_path):
    home, project = tmp_path / "user", tmp_path / "project"
    save(home / ".claude/settings.json", {"enabledPlugins": {"omc@test": True}})
    save(project / ".claude/settings.local.json", {"enabledPlugins": {"omc@test": False}, "disableAllHooks": True})
    value = capabilities.discover(user_home=home, project_root=project)
    assert not value["hooks"]
    assert any("disableAllHooks" in warning for warning in value["warnings"])


def test_malformed_oversized_and_non_regular_files_warn(tmp_path):
    path = save(tmp_path / ".claude/settings.json", {})
    path.write_text('{"env":{"TOKEN":"secret"},broken')
    big = skill(tmp_path, ".agents", "big", "x" * (capabilities.LIMIT + 1))
    fifo = big.parent.parent / "fifo/SKILL.md"
    fifo.parent.mkdir()
    os.mkfifo(fifo)
    value = capabilities.discover(user_home=tmp_path)
    assert not value["skills"] and not value["hooks"]
    assert len(value["warnings"]) == 3
    assert "secret" not in json.dumps(value)


def test_directory_limit_is_reported(tmp_path, monkeypatch):
    monkeypatch.setattr(capabilities, "ENTRY_LIMIT", 2)
    for i in range(3):
        skill(tmp_path, ".claude", str(i), "---\ndescription: test\n---\n")
    value = capabilities.discover(user_home=tmp_path)
    assert len(value["skills"]) == 2
    assert any("scan limit" in warning for warning in value["warnings"])


def test_symlink_settings_are_not_read(tmp_path):
    source = save(tmp_path / "outside.json", {"hooks": {"Stop": []}})
    directory = tmp_path / ".claude"
    directory.mkdir()
    (directory / "settings.json").symlink_to(source)
    value = capabilities.discover(user_home=tmp_path)
    assert not value["hooks"] and any("Symbolic-link" in warning for warning in value["warnings"])


def test_missing_project_is_actionable(tmp_path):
    with pytest.raises(ValueError, match="does not exist"):
        capabilities.discover(user_home=tmp_path, project_root=tmp_path / "missing")


def test_cli_discovery_does_not_create_database(tmp_path, capsys):
    from praxismesh.cli import main
    state = tmp_path / "state"
    assert main(["--data-home", str(state), "skills", "--user-home", str(tmp_path)]) == 0
    value = json.loads(capsys.readouterr().out)
    assert value["client_loaded"] == "unverified" and value["recommendations"][0]["id"] == "find-skills"
    assert not state.exists()
