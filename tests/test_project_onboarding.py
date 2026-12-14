"""Deterministic contracts for project-local usage guide integration."""
import pytest

from praxismesh.core.models import Run
from praxismesh.project_onboarding import onboard
from praxismesh.sdk import Platform


@pytest.fixture
def project_platform(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        yield platform, project, workspace


def test_preview_is_read_only(project_platform):
    platform, project, workspace = project_platform

    result = onboard(platform, workspace.id)

    assert result["status"] == "planned"
    assert result["task"] is None and result["run"] is None
    assert not (project / "docs").exists()
    assert not (project / "AGENTS.md").exists()
    assert result["files"] == [
        {"path": "docs/PRAXISMESH.md", "action": "create"},
        {"path": "AGENTS.md", "action": "create"},
    ]


def test_apply_is_idempotent_and_preserves_existing_agents(project_platform):
    platform, project, workspace = project_platform
    original = b"# Existing instructions\nKeep this byte sequence.\n"
    (project / "AGENTS.md").write_bytes(original)

    first = onboard(platform, workspace.id, apply=True)
    second = onboard(platform, workspace.id, apply=True)

    assert first["status"] == second["status"] == "ready"
    assert (project / "AGENTS.md").read_bytes().startswith(original)
    assert (project / "AGENTS.md").read_bytes().count(b"docs/PRAXISMESH.md") == 1
    assert second["files"] == [
        {"path": "docs/PRAXISMESH.md", "action": "unchanged"},
        {"path": "AGENTS.md", "action": "unchanged"},
    ]


def test_custom_guide_is_preserved(project_platform):
    platform, project, workspace = project_platform
    docs = project / "docs"
    docs.mkdir()
    guide = docs / "PRAXISMESH.md"
    guide.write_text("# Project-owned guide\n", encoding="utf-8")

    result = onboard(platform, workspace.id, apply=True)

    assert guide.read_text(encoding="utf-8") == "# Project-owned guide\n"
    assert result["files"][0] == {"path": "docs/PRAXISMESH.md", "action": "preserved"}


def test_conflicting_symlink_is_rejected_before_any_write(project_platform, tmp_path):
    platform, project, workspace = project_platform
    outside = tmp_path / "outside"
    outside.mkdir()
    (project / "docs").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="symbolic link"):
        onboard(platform, workspace.id, apply=True)

    assert not (project / "AGENTS.md").exists()
    assert not (outside / "PRAXISMESH.md").exists()


def test_temporary_workspace_is_rejected(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    with Platform(tmp_path / "state") as platform:
        workspace = platform.workspaces.attach(project, kind="temporary")
        with pytest.raises(ValueError, match="persistent"):
            onboard(platform, workspace.id)


def test_arguments_are_rejected_without_apply(project_platform):
    platform, _, workspace = project_platform

    with pytest.raises(ValueError, match="apply=True"):
        onboard(platform, workspace.id, runtime="native")
    with pytest.raises(ValueError, match="model"):
        onboard(platform, workspace.id, apply=True, model="model-only")
    with pytest.raises(ValueError, match="finite and positive"):
        onboard(platform, workspace.id, timeout=0)


def test_agent_task_is_reused_without_a_second_task_or_run(project_platform):
    platform, project, workspace = project_platform

    first = onboard(platform, workspace.id, apply=True, agent_task=True)
    second = onboard(platform, workspace.id, apply=True, agent_task=True)

    tasks = platform.tasks.list(workspace.id)
    assert first["task"] is not None
    assert second["task"].id == first["task"].id
    assert len(tasks) == 1
    assert platform.tasks.runs(first["task"].id) == []
    assert not (project / "docs" / "PRAXISMESH_PROJECT.md").exists()


def test_runtime_call_is_explicit_and_local_result_stays_unverified(project_platform, monkeypatch):
    platform, project, workspace = project_platform
    calls = []

    def fake_run(task_id, runtime, *, model=None, timeout=None):
        calls.append((task_id, runtime, model, timeout))
        target = project / "docs" / "PRAXISMESH_PROJECT.md"
        target.write_text("# Generated project guide\n", encoding="utf-8")
        return Run("run_synthetic", task_id, runtime, "failed", result={"synthetic": True})

    monkeypatch.setattr(platform, "run", fake_run)
    result = onboard(platform, workspace.id, apply=True, agent_task=True,
                     runtime="synthetic-runtime", model="synthetic-model", timeout=12)

    assert calls == [(result["task"].id, "synthetic-runtime", "synthetic-model", 12)]
    assert result["run"].status == "failed"
    assert result["agent_status"] == "failed"
    assert result["agent_document_present"]
    assert result["verification"] == "unverified"
    assert result["status"] == "ready"


def test_existing_project_document_prevents_new_task(project_platform):
    platform, project, workspace = project_platform
    docs = project / "docs"
    docs.mkdir()
    (docs / "PRAXISMESH_PROJECT.md").write_text("# Existing\n", encoding="utf-8")

    result = onboard(platform, workspace.id, apply=True, agent_task=True, runtime="unused")

    assert result["task"] is None and result["run"] is None
    assert (docs / "PRAXISMESH_PROJECT.md").read_text(encoding="utf-8") == "# Existing\n"
