"""Deterministic periodic scans retain valid model understanding, using unified-platform synthetic Runtime only."""
import json
from pathlib import Path

import pytest

from praxismesh.intelligence import Limits
from praxismesh.intelligence_models import SemanticBudget
from test_intelligence_service import connected, understand


@pytest.mark.parametrize("full", [False, True])
def test_static_scan_preserves_valid_semantics_and_next_explicit_analysis_reuses_them(connected, full):
    platform, workspace, factory = connected
    budget = SemanticBudget(max_sub_calls=2, max_request_bytes=8000)
    first = understand(platform, workspace, execute=True, budget=budget)
    count = len(factory.started)
    scanned = platform.scan(workspace.id, full=full)
    assert scanned["semantic"]["module_summaries"] == first["semantic"]["module_summaries"]
    assert scanned["semantic"]["global_architecture"] == first["semantic"]["global_architecture"]
    assert scanned["semantic"]["analysis"]["budget"] == first["semantic"]["analysis"]["budget"]
    assert scanned["semantic"]["analysis"]["runtime_runs"] == first["semantic"]["analysis"]["runtime_runs"]
    assert scanned["semantic"]["runtime_verified"] is False
    assert len(factory.started) == count
    second = understand(platform, workspace, execute=True, budget=budget)
    assert len(factory.started) == count
    assert {row["run_id"] for row in second["semantic"]["analysis"]["runtime_runs"]} == {
        row["run_id"] for row in first["semantic"]["analysis"]["runtime_runs"]}
    baseline = json.loads(platform.store.connection.execute(
        "SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone()[0])
    assert baseline["semantic"]["model_understanding"] == "unknown"
    assert "analysis" not in baseline["semantic"]


def test_scan_invalidates_changed_region_and_global_but_reuses_other_region(connected):
    platform, workspace, factory = connected
    first = understand(platform, workspace, execute=True)
    count = len(factory.started)
    (Path(workspace.root) / "alpha/a.py").write_text("def changed(): pass\n")
    scanned = platform.scan(workspace.id)
    beta = next(row for row in scanned["physical"]["regions"] if row["path"] == "beta")
    summaries = scanned["semantic"]["module_summaries"]
    assert [row["region_id"] for row in summaries] == [beta["id"]]
    assert summaries[0] in first["semantic"]["module_summaries"]
    assert scanned["semantic"]["global_architecture"] is None
    assert scanned["semantic"]["areas"] == []
    assert scanned["semantic"]["inferred_dependencies"] == []
    references = scanned["semantic"]["analysis"]["runtime_runs"]
    assert len(references) == 1
    assert references[0]["tier"] == "sub" and references[0]["region_id"] == beta["id"]
    assert len(factory.started) == count
    second = understand(platform, workspace, execute=True)
    new = factory.started[count:]
    assert [runtime.semantic_request["tier"] for runtime in new] == ["sub", "super"]
    assert new[0].semantic_request["payload"]["region"]["path"] == "alpha"
    assert second["semantic"]["model_understanding"] == "analyzed"


def test_partial_scan_does_not_claim_unobserved_model_knowledge_or_replace_baseline(connected, monkeypatch):
    from praxismesh import intelligence

    platform, workspace, factory = connected
    understand(platform, workspace, execute=True)
    count = len(factory.started)
    baseline = platform.store.connection.execute(
        "SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone()[0]
    analyze = intelligence.analyze
    monkeypatch.setattr(intelligence, "analyze", lambda root, previous: analyze(root, previous, limits=Limits(max_files=1)))
    scanned = platform.scan(workspace.id)
    assert scanned["status"] == "partial"
    observed = {row["id"] for row in scanned["physical"]["regions"]}
    summaries = scanned["semantic"]["module_summaries"]
    assert {row["region_id"] for row in summaries} <= observed
    assert scanned["semantic"]["global_architecture"] is None
    assert scanned["semantic"]["model_understanding"] != "analyzed"
    assert scanned["semantic"]["runtime_verified"] is False
    assert len(factory.started) == count
    assert platform.store.connection.execute(
        "SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone()[0] == baseline
