"""Skills bundles reuse ownership, CAS and rollback independently of platform Hook integration."""
import json

import pytest

from praxismesh.client_install import manage


def call(root, action="install", **kwargs):
    return manage(action, client=kwargs.pop("client", "claude-code"), client_home=root,
                  data_home=root / "state", bundle="skills", **kwargs)


def test_skills_only_does_not_modify_settings(tmp_path):
    settings = tmp_path / ".claude/settings.json"
    settings.parent.mkdir()
    settings.write_text('{"hooks":{"SessionStart":[{"hooks":[{"type":"command","command":"user-hook"}]}]},"permissions":{"deny":["Bash(*)"]}}')
    before = settings.read_bytes()
    assert call(tmp_path)["status"] == "planned"
    assert not (settings.parent / "skills").exists()
    result = call(tmp_path, apply=True)
    assert result["status"] == "installed" and not result["hook_registered"]
    assert settings.read_bytes() == before
    guide = settings.parent / "skills/praxismesh-skills/SKILL.md"
    text = guide.read_text()
    assert "skills --project ." in text and "{{command}}" not in text
    assert "# Skills and hooks" in text
    assert not any(0x3400 <= ord(char) <= 0x9FFF for char in text)
    assert call(tmp_path, apply=True)["status"] == "unchanged"
    assert call(tmp_path, "uninstall", apply=True)["status"] == "removed"
    assert not guide.exists() and settings.read_bytes() == before


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_bundles_coexist_and_uninstall_independently(tmp_path, client):
    assert call(tmp_path, client=client, scope="project", apply=True)["status"] == "installed"
    platform = manage("install", client=client, client_home=tmp_path, data_home=tmp_path / "state",
                      scope="project", apply=True)
    assert platform["status"] == "installed", platform
    assert call(tmp_path, client=client, scope="project", apply=True)["status"] == "unchanged"
    base = tmp_path / (".claude" if client == "claude-code" else ".agents")
    assert call(tmp_path, "uninstall", client=client, scope="project", apply=True)["status"] == "removed"
    assert (base / "skills/praxismesh/SKILL.md").is_file()
    assert manage("status", client=client, client_home=tmp_path, data_home=tmp_path / "state", scope="project")["status"] == "installed"


def test_discovery_user_edits_are_preserved(tmp_path):
    assert call(tmp_path, apply=True)["status"] == "installed"
    guide = tmp_path / ".claude/skills/praxismesh-skills/SKILL.md"
    guide.write_text("user content")
    assert call(tmp_path, "uninstall", apply=True)["status"] == "conflict"
    assert call(tmp_path, apply=True)["status"] == "conflict"
    assert guide.read_text() == "user content"


def test_cli_skills_bundle_plan_and_apply(tmp_path, capsys):
    from praxismesh.cli import main
    args = ["--data-home", str(tmp_path / "state"), "integration", "install", "--client", "codex",
            "--client-home", str(tmp_path), "--bundle", "skills"]
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "planned"
    assert main([*args, "--apply"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "installed"
    assert not (tmp_path / "state").exists()
