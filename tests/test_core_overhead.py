"""Offline Core benchmark plans, actual Role flow and failure evidence."""
import importlib.util
import json
from pathlib import Path
import stat
import subprocess
import sys

import pytest

spec = importlib.util.spec_from_file_location("core_overhead", Path(__file__).parents[1] / "benchmarks/core_overhead.py")
benchmark = importlib.util.module_from_spec(spec)
spec.loader.exec_module(benchmark)


def test_default_plan_has_no_platform_or_files(tmp_path, monkeypatch):
    import praxismesh.sdk
    monkeypatch.setattr(praxismesh.sdk, "Platform", lambda *_a, **_kw: pytest.fail("Planning must not load platform state"))
    output = tmp_path / "not-created"
    plan = benchmark.run_core_overhead(output)
    assert plan["execute"] is False and plan["planned_trials"] == 18
    assert plan["model_calls"] == 0 and not output.exists()


@pytest.mark.parametrize("bad", [True, 0, 4, 1.5, "1"])
def test_budgets_rejected_before_writing(tmp_path, bad):
    for parameter in ("pairs", "batches"):
        with pytest.raises(ValueError, match=parameter):
            benchmark.run_core_overhead(tmp_path / "never", execute=True, **{parameter: bad})
    assert not (tmp_path / "never").exists()


def test_existing_or_broken_link_output_is_not_reused(tmp_path):
    with pytest.raises(ValueError, match="new"):
        benchmark.run_core_overhead(tmp_path)
    link = tmp_path / "link"
    link.symlink_to(tmp_path / "missing")
    with pytest.raises(ValueError, match="new"):
        benchmark.run_core_overhead(link)
    assert link.is_symlink() and not (tmp_path / "missing").exists()


def test_real_role_lifecycle_artifact_and_saved_summary(tmp_path):
    from praxismesh.sdk import Platform
    output = tmp_path / "measured"
    report = benchmark.run_core_overhead(output, batches=1, pairs=2, execute=True)
    assert report["status"] == "completed" and report["model_calls"] == 0
    assert [(row["pair"], row["mode"]) for row in report["rows"]] == [
        (0, "direct"), (0, "platform"), (1, "platform"), (1, "direct")]
    assert json.loads((output / "result.json").read_text()) == report
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "result.json").stat().st_mode) == 0o600
    for row in report["rows"]:
        trial = output / f"0-{row['pair']}-{row['mode']}"
        assert (trial / "project/answer.txt").read_bytes() == b"HELLO\n"
        assert row["elapsed_seconds"] >= 0 and row["artifact_verified"] is True
        if row["mode"] == "platform":
            assert row["task_state"] == "done"
            with Platform(trial / "state") as api:
                workspace = api.workspaces.attach(trial / "project")
                tasks = api.tasks.list(workspace.id)
                assert len(tasks) == 1 and tasks[0].status == "done"
                assert len(api.tasks.runs(tasks[0].id)) == 1
    for mode in ("direct", "platform"):
        assert report["summary"][mode]["samples"] == 2
    assert not (output / "failure.json").exists()


def test_failure_preserves_prior_rows_and_current_artifact(tmp_path, monkeypatch):
    original = benchmark._produce
    calls = []
    def failing(project):
        calls.append(project)
        result = original(project)
        if len(calls) == 2:
            raise ValueError("explicit fixture failure")
        return result
    monkeypatch.setattr(benchmark, "_produce", failing)
    output = tmp_path / "failed"
    with pytest.raises(ValueError, match="explicit fixture failure"):
        benchmark.run_core_overhead(output, batches=1, pairs=2, execute=True)
    failure = json.loads((output / "failure.json").read_text())
    assert failure["status"] == "failed" and len(failure["completed_rows"]) == 1
    assert failure["unrun_trials"] == 2 and len(calls) == 2
    assert (output / "0-0-platform/project/answer.txt").read_bytes() == b"HELLO\n"
    assert (output / "0-0-platform/state/platform.sqlite3").is_file()
    assert not (output / "result.json").exists() and not (output / "0-1-platform").exists()


def test_cli_default_does_not_create_output(tmp_path):
    output = tmp_path / "plan-only"
    result = subprocess.run([sys.executable, "-I", str(Path(benchmark.__file__)),
                             "--output", str(output), "--pairs", "1", "--batches", "1"],
                            check=True, capture_output=True, text=True, timeout=10)
    assert json.loads(result.stdout)["planned_trials"] == 2
    assert not output.exists()
