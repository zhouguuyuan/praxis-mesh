"""Source CLI to Platform to a temporary project; a synthetic Runtime does not prove real-model acceptance."""
import json

import pytest

from praxismesh.cli import main
from praxismesh.core.models import Run
from praxismesh.sdk import Platform


def project(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / ".git").mkdir()
    (root / "AGENTS.md").write_text("# Existing instructions\n\nKeep user work.\n", encoding="utf-8")
    return root, tmp_path / "state"


def test_cli_normal_attach_stays_noninvasive_then_preview_and_apply(tmp_path, capsys):
    root, home = project(tmp_path)
    prefix = ["--data-home", str(home), "workspace"]
    assert main(prefix + ["attach", str(root), "--kind", "persistent"]) == 0
    workspace = json.loads(capsys.readouterr().out)
    assert not (root / "docs").exists()
    args = prefix + ["onboard", workspace["id"]]
    assert main(args) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["status"] == "planned"
    assert not (root / "docs").exists()
    assert main(args + ["--apply"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["status"] == "ready"
    assert result["workspace"]["id"] == workspace["id"]
    assert result["task"] is None and result["run"] is None
    guide = (root / "docs" / "PRAXISMESH.md").read_text(encoding="utf-8")
    assert "praxismesh" in guide
    assert str(home) not in guide and workspace["id"] not in guide
    agents = (root / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith("# Existing instructions\n\nKeep user work.\n")
    assert "docs/PRAXISMESH.md" in agents
    assert main(args + ["--apply"]) == 0
    capsys.readouterr()
    assert (root / "AGENTS.md").read_text(encoding="utf-8") == agents


def test_cli_one_command_prepares_only_one_persistent_agent_task(tmp_path, capsys):
    root, home = project(tmp_path)
    args = ["--data-home", str(home), "workspace", "attach", str(root),
            "--kind", "persistent", "--onboard", "--agent-task"]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["task"] is not None and first["run"] is None
    assert main(args) == 0
    second = json.loads(capsys.readouterr().out)
    assert second["task"]["id"] == first["task"]["id"]
    with Platform(home) as platform:
        tasks = platform.tasks.list(first["workspace"]["id"])
        assert len(tasks) == 1
        assert tasks[0].owner_role_id is not None
        assert platform.tasks.runs(tasks[0].id) == []


@pytest.mark.parametrize("options", [["--onboard"], ["--runtime", "fixture"], ["--agent-task"]])
def test_cli_does_not_silently_upgrade_or_start_agent(tmp_path, capsys, options):
    root, home = project(tmp_path)
    assert main(["--data-home", str(home), "workspace", "attach", str(root), *options]) == 2
    captured = capsys.readouterr()
    assert "error" in json.loads(captured.err)
    assert not (root / "docs").exists()
    with Platform(home) as platform:
        assert platform.workspaces.list() == []


@pytest.mark.parametrize("status,write_document,expected", [
    ("failed", False, 2), ("unknown", False, 2),
    ("succeeded", False, 2), ("succeeded", True, 0),
])
def test_cli_explicit_runtime_reports_actual_run_and_document(tmp_path, capsys, monkeypatch,
                                                            status, write_document, expected):
    root, home = project(tmp_path)
    calls = []

    def synthetic_run(self, task_id, runtime, *, model=None, timeout=600):
        calls.append((task_id, runtime, model, timeout))
        if write_document:
            (root / "docs" / "PRAXISMESH_PROJECT.md").write_text("# Synthetic project guide\n", encoding="utf-8")
        return Run("synthetic-cli-run", task_id, runtime, status,
                   result={"fixture": True, "verification": "not_a_real_model"})

    monkeypatch.setattr(Platform, "run", synthetic_run)
    assert main(["--data-home", str(home), "workspace", "attach", str(root),
                 "--kind", "persistent", "--onboard", "--runtime", "fixture-cli",
                 "--model", "explicit-fixture-model", "--timeout", "30"]) == expected
    result = json.loads(capsys.readouterr().out)
    assert result["run"]["status"] == status
    assert result["agent_document_present"] is write_document
    assert calls == [(result["task"]["id"], "fixture-cli", "explicit-fixture-model", 30)]
    assert result["task"]["status"] != "succeeded"
