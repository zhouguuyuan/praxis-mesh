"""Pi 原生技能目录的安装、撤回与能力发现契约。"""

import json

from praxismesh import client_capabilities
from praxismesh.client_install import manage


def call(root, action="install", *, bundle="platform", **kwargs):
    return manage(
        action,
        client="pi",
        client_home=root,
        data_home=root / "state",
        bundle=bundle,
        **kwargs,
    )


def skill_path(root, name, scope="user"):
    base = root / ".pi" / ("agent" if scope == "user" else "") / "skills"
    return base / name / "SKILL.md"


def write_skill(path, name, description):
    path.parent.mkdir(parents=True)
    path.write_text(f"---\nname: {name}\ndescription: {description}\n---\n")


def test_pi_skills_plan_writes_nothing(tmp_path):
    result = call(tmp_path, scope="user")

    assert result["status"] == "planned"
    assert list(tmp_path.iterdir()) == []


def test_pi_user_install_reuses_skills_bundle_without_settings_or_hooks(tmp_path):
    settings = tmp_path / ".pi" / "agent" / "settings.json"
    settings.parent.mkdir(parents=True)
    settings.write_text(json.dumps({"user": "unchanged", "permissions": {"deny": ["Read(*)"]}}))
    before = settings.read_bytes()
    unrelated = tmp_path / ".pi" / "agent" / "skills" / "local" / "SKILL.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("user skill")

    result = call(tmp_path, scope="user", apply=True)

    assert result["status"] == "installed"
    assert not result["hook_registered"]
    assert skill_path(tmp_path, "praxismesh", "user").is_file()
    assert not skill_path(tmp_path, "praxismesh-skills").exists()
    assert call(tmp_path, bundle="skills", apply=True)["status"] == "installed"
    assert skill_path(tmp_path, "praxismesh-skills").is_file()
    assert settings.read_bytes() == before
    assert unrelated.read_text() == "user skill"
    assert not (tmp_path / ".claude").exists()


def test_pi_user_uninstall_removes_only_installed_skills(tmp_path):
    unrelated = tmp_path / ".pi" / "agent" / "skills" / "keep" / "SKILL.md"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text("keep this user skill")
    settings = tmp_path / ".pi" / "agent" / "settings.json"
    settings.write_text('{"keep": true}')
    before = settings.read_bytes()

    assert call(tmp_path, scope="user", apply=True)["status"] == "installed"
    assert call(tmp_path, bundle="skills", apply=True)["status"] == "installed"
    assert call(tmp_path, "uninstall", bundle="skills", apply=True)["status"] == "removed"
    assert skill_path(tmp_path, "praxismesh").exists()
    result = call(tmp_path, "uninstall", scope="user", apply=True)

    assert result["status"] == "removed"
    assert not skill_path(tmp_path, "praxismesh", "user").exists()
    assert not skill_path(tmp_path, "praxismesh-skills", "user").exists()
    assert unrelated.read_text() == "keep this user skill"
    assert settings.read_bytes() == before
    assert not (tmp_path / ".claude").exists()


def test_pi_user_install_refuses_local_skill_conflict_without_writes(tmp_path):
    conflicting = skill_path(tmp_path, "praxismesh", "user")
    conflicting.parent.mkdir(parents=True)
    conflicting.write_text("user-owned Pi skill")
    before = conflicting.read_bytes()

    result = call(tmp_path, scope="user", apply=True)

    assert result["status"] == "conflict"
    assert conflicting.read_bytes() == before
    assert not skill_path(tmp_path, "praxismesh-skills", "user").exists()
    assert not (tmp_path / ".claude").exists()


def test_pi_user_and_project_skills_are_discovered(tmp_path):
    home, project = tmp_path / "home", tmp_path / "project"
    write_skill(
        skill_path(home, "user-skill", "user"),
        "user-skill",
        "Pi user skill",
    )
    write_skill(
        skill_path(project, "project-skill", "project"),
        "project-skill",
        "Pi project skill",
    )

    assert call(project, scope="project", apply=True)["status"] == "installed"
    value = client_capabilities.discover(user_home=home, project_root=project)

    assert {
        (skill["name"], skill["client"], skill["scope"])
        for skill in value["skills"]
    } == {
        ("user-skill", "pi", "user"),
        ("project-skill", "pi", "project"),
        ("praxismesh", "pi", "project"),
    }
    assert value["client_loaded"] == "unverified"
