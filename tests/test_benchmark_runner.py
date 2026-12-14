"""Run small synthetic subprocesses to verify the evaluator, not claim performance benefits."""
import importlib.util
import json
from pathlib import Path
import stat
import subprocess
import sys

import pytest

from praxismesh.orchestration import RuntimeBinding, TaskFeatures
from praxismesh.sdk import Platform
from praxismesh.runtime.claude_code import ClaudeCodeRuntime

spec = importlib.util.spec_from_file_location("praxismesh_benchmark_runner", Path(__file__).parents[1] / "benchmarks" / "runner.py")
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)


@pytest.fixture
def synthetic(tmp_path):
    script = tmp_path / "synthetic_benchmark.py"
    script.write_text('''
import json,sys
from pathlib import Path
Path("captured.txt").write_text(sys.stdin.read())
Path("answer.txt").write_text("correct")
mode=sys.argv[1]
record={"type":"result","subtype":"error" if mode=="fail" else "success","is_error":mode=="fail",
        "total_cost_usd":0.25,"usage":{"input_tokens":2,"output_tokens":3}}
if mode=="denied": record["permission_denials"]=[{"tool_name":"Write"}]
print(json.dumps(record))
raise SystemExit(3 if mode=="fail" else 0)
''')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            assert not (Path(request.cwd) / "answer.txt").exists()
            calls.append(request)
            return [sys.executable, "-I", str(script), self.mode]
    def factory(name, home, **options):
        runtime = Synthetic(home, executable=sys.executable)
        runtime.mode = factory.mode
        return runtime
    factory.mode = "normal"
    return factory, calls


def sample():
    return runner.BenchmarkCase("synthetic", "needle", {"src/main.py":"def before(): return 1\n"},
                                memories=("needle explicitly seeded knowledge",))


def verify(case, path):
    correct = (path / "answer.txt").read_text() == "correct"
    return runner.Verification(correct, f"host checked {case.id}/answer.txt content")


def collaborative_case(case_id="team"):
    return runner.BenchmarkCase(case_id, "needle complete final artifact", {"src/main.py":"def value(): return 2\n"},
        memories=("needle seeded fixture knowledge",), features=TaskFeatures(complexity="high"),
        handoff_goal="needle delegated artifact", handoff_features=TaskFeatures(complexity="low"))


def verify_handoff(case, workspace):
    correct = (workspace / "handoff.txt").read_text() == "verified-part"
    return runner.Verification(correct, "host verified handoff.txt; consume its actual data, not a native success claim")


@pytest.fixture
def collaborating(tmp_path):
    script = tmp_path / "collaborative_benchmark.py"
    script.write_text('''
import json,sys
from pathlib import Path
prompt=sys.stdin.read()
mode=sys.argv[1]
if "needle delegated artifact" in prompt:
    Path("handoff.txt").write_text("verified-part")
    Path("captured-handoff.txt").write_text(prompt)
else:
    assert Path("handoff.txt").read_text()=="verified-part"
    assert "dependencies" in prompt and "handoff.txt" in prompt
    Path("answer.txt").write_text("correct")
    Path("captured-coordinator.txt").write_text(prompt)
record={"type":"result","subtype":"success","is_error":False,
        "total_cost_usd":0.25,"usage":{"input_tokens":2,"output_tokens":3}}
if mode=="denied": record["permission_denials"]=[{"tool_name":"Write"}]
if mode=="unknown": record={"type":"unrecognized"}
print(json.dumps(record))
''')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            calls.append(request)
            return [sys.executable, "-I", str(script), factory.mode]
    def factory(name, home, **options):
        return Synthetic(home, executable=sys.executable)
    factory.mode = "normal"
    return factory, calls, script


@pytest.fixture
def context_indexes():
    from praxismesh.context import ContextEngine

    indexes = []
    class Index:
        def __init__(self, path):
            self.path, self.ids, self.queries, self.closed = path, [], [], False
            self.fail_index = self.fail_query = False

        def index(self, store, scope, ids):
            if self.fail_index:
                raise PermissionError("synthetic local index denied")
            self.ids = list(ids)
            self.contents = [ContextEngine(store).get(scope, item)["content"] for item in ids]
            return {"indexed": len(ids), "model_id": "synthetic-test-only", "mode": "local"}

        def for_scope(self, store, scope):
            owner = self
            class Search:
                def search(self, query, limit):
                    assert not owner.closed
                    owner.queries.append((scope.workspace_id, query))
                    if owner.fail_query:
                        raise RuntimeError("synthetic vector failure")
                    return owner.ids[:limit]
            return Search()

        def close(self):
            self.closed = True

    def factory(path):
        index = Index(path)
        indexes.append(index)
        return index
    return factory, indexes


def test_vector_plan_never_constructs_index_or_changes_default_budget(tmp_path, context_indexes):
    factory, indexes = context_indexes
    output = tmp_path / "vector-plan"
    plan = runner.run_benchmark([sample()], output, runtime="claude-code", variants=["memory"],
                                context_index_factory=factory)
    assert plan["memory_retrieval"] == "host_local_vector_and_fts5"
    assert plan["planned_runs"] == 1 and not indexes and not output.exists()
    assert runner.run_benchmark([sample()], output, runtime="claude-code")["memory_retrieval"] == "sqlite_fts5"
    with pytest.raises(ValueError, match="trusted host"):
        runner.run_benchmark([sample()], output, runtime="claude-code", variants=["memory"], context_index_factory={})
    with pytest.raises(ValueError, match="leaving other baselines unchanged"):
        runner.run_benchmark([sample()], output, runtime="claude-code", context_index_factory=factory)
    assert not indexes and not output.exists()


def test_memory_index_is_fresh_per_trial_and_reaches_real_runtime_prompt(tmp_path, synthetic, context_indexes):
    runtime, calls = synthetic
    factory, indexes = context_indexes
    secret = "cobalt ledger violet"
    cases = [runner.BenchmarkCase(name, "needle", {"input.txt":"fixture"}, memories=(secret,)) for name in ("one", "two")]
    result = runner.run_benchmark(cases, tmp_path / "vectors", runtime="claude-code", variants=["native", "platform", "memory"],
        context_index_factory=factory, runtime_factory=runtime, execute=True, verifier=verify, max_runs=6, timeout=5)
    assert len(calls) == 6 and len(indexes) == 2
    assert indexes[0].path != indexes[1].path and not set(indexes[0].ids) & set(indexes[1].ids)
    for row in result["records"]:
        prompt = (Path(row["workspace"]) / "captured.txt").read_text()
        seeded = row["variant"] == "memory"
        assert (secret in prompt) is seeded
        assert row["vector_index"]["requested"] is seeded
        if seeded:
            assert row["vector_index"]["index_result"]["indexed"] == 1
            assert '"status":"available"' in prompt
        else:
            assert row["vector_index"]["index_result"] is None
    assert all(index.closed and index.queries and index.contents == [secret] for index in indexes)
    assert all(index.path.name == "vector-index" for index in indexes)


def test_full_vector_index_is_consumed_by_both_actual_stages(tmp_path, collaborating, context_indexes):
    runtime, calls, _ = collaborating
    factory, indexes = context_indexes
    case = runner.BenchmarkCase("vector-full", "needle complete final artifact", {"input.txt":"fixture"},
        memories=("cobalt ledger violet",), handoff_goal="needle delegated artifact")
    result = runner.run_benchmark([case], tmp_path / "full-vectors", runtime="claude-code", variants=["collaboration", "full"],
        bindings={"sub": RuntimeBinding("claude-code")}, context_index_factory=factory, runtime_factory=runtime,
        execute=True, verifier=verify, handoff_verifier=verify_handoff, max_runs=4, timeout=5)
    assert len(calls) == 4 and len(indexes) == 1 and len(indexes[0].queries) == 2
    assert indexes[0].closed and len({workspace for workspace, _ in indexes[0].queries}) == 1
    for row in result["records"]:
        assert row["goal_verified"] is True
        for stage in ("handoff", "coordinator"):
            prompt = (Path(row["workspace"]) / f"captured-{stage}.txt").read_text()
            assert ("cobalt ledger violet" in prompt) is (row["variant"] == "full")
            if row["variant"] == "full":
                assert '"status":"available"' in prompt


def test_index_permission_denial_closes_index_and_stops_before_any_runtime(tmp_path, synthetic, context_indexes):
    runtime, calls = synthetic
    factory, indexes = context_indexes
    def denied(path):
        index = factory(path)
        index.fail_index = True
        return index
    result = runner.run_benchmark([sample()], tmp_path / "vector-denied", runtime="claude-code", variants=["memory", "native"],
        context_index_factory=denied, runtime_factory=runtime, execute=True, verifier=verify, timeout=5)
    assert not calls and len(result["records"]) == 1 and indexes[0].closed
    row = result["records"][0]
    assert row["native_started"] is False and row["execution_status"] == "blocked" and row["goal_verified"] is None
    assert row["error"]["type"] == "PermissionError" and row["vector_index"]["index_result"] is None
    assert row["execution_seconds"] == 0 and row["setup_seconds"] > 0
    skipped = json.loads((Path(result["output"]) / "not-run.jsonl").read_text())
    assert skipped["variant"] == "native"


@pytest.mark.parametrize("receipt", [{"indexed": False}, {"indexed": 0}, {"indexed": 1, "value": float("nan")},
                                    {"indexed": 1, "value": object()}, {"indexed": 1, "value": "x" * 16_384}])
def test_invalid_index_receipt_never_starts_runtime_and_releases_resources(tmp_path, synthetic, context_indexes, receipt):
    runtime, calls = synthetic
    factory, indexes = context_indexes
    def invalid(path):
        index = factory(path)
        index.index = lambda *args: receipt
        return index
    result = runner.run_benchmark([sample()], tmp_path / "invalid-index", runtime="claude-code", variants=["memory"],
        context_index_factory=invalid, runtime_factory=runtime, execute=True, verifier=verify, timeout=5)
    row = result["records"][0]
    assert not calls and indexes[0].closed and row["native_started"] is False
    assert row["error"]["type"] in {"TypeError", "ValueError"}
    assert row["vector_index"]["index_result"] is None and row["goal_verified"] is None
    assert row["execution_seconds"] == 0 and row["setup_seconds"] > 0


def test_vector_query_degradation_keeps_actual_fallback_in_prompt(tmp_path, synthetic, context_indexes):
    runtime, _ = synthetic
    factory, indexes = context_indexes
    def degraded(path):
        index = factory(path)
        index.fail_query = True
        return index
    result = runner.run_benchmark([sample()], tmp_path / "vector-fallback", runtime="claude-code", variants=["memory"],
        context_index_factory=degraded, runtime_factory=runtime, execute=True, verifier=verify, timeout=5)
    row = result["records"][0]
    prompt = (Path(row["workspace"]) / "captured.txt").read_text()
    assert row["vector_index"]["index_result"]["indexed"] == 1
    assert '"status":"degraded"' in prompt and '"fallback":"sqlite_fts5"' in prompt
    assert "needle explicitly seeded knowledge" in prompt and indexes[0].closed


def test_benchmark_consumes_real_optional_qdrant_index(tmp_path, synthetic):
    pytest.importorskip("qdrant_client")
    from praxismesh.vectors import QdrantMemoryIndex

    runtime, calls = synthetic
    encoded, locations = [], []
    class Embedder:
        dimension, model_id = 2, "synthetic-constant-not-bge"
        def encode(self, texts):
            encoded.extend(texts)
            return [[1.0, 0.0] for _ in texts]
    def factory(path):
        locations.append(path)
        return QdrantMemoryIndex(path, Embedder())
    case = runner.BenchmarkCase("qdrant", "needle", {"input.txt":"fixture"}, memories=("cobalt ledger violet",))
    result = runner.run_benchmark([case], tmp_path / "qdrant-bench", runtime="claude-code", variants=["memory"],
        context_index_factory=factory, runtime_factory=runtime, execute=True, verifier=verify, timeout=5)
    row = result["records"][0]
    assert row["goal_verified"] is True and len(calls) == 1 and "needle" in encoded
    assert row["vector_index"]["index_result"]["model_id"] == Embedder.model_id
    prompt = (Path(row["workspace"]) / "captured.txt").read_text()
    assert "cobalt ledger violet" in prompt and '"status":"available"' in prompt
    with QdrantMemoryIndex(locations[0], Embedder()):
        pass  # Reopening the same path proves the original local client lock was released.


def test_plan_is_default_and_has_no_execution_or_filesystem_side_effect(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "not-created"
    plan = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                                variants=runner.VARIANTS, bindings={"sub":RuntimeBinding("claude-code")})
    assert plan["planned_runs"] == 5 and plan["execute"] is False
    assert not calls and not output.exists()
    assert "not_unwrapped_cli" in plan["baseline"]


def test_all_five_variants_consume_real_services_and_independent_workspace(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "experiment"
    result = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
        variants=runner.VARIANTS, bindings={"sub":RuntimeBinding("claude-code")}, execute=True, verifier=verify, timeout=5)
    rows = result["records"]
    assert len(rows) == len(calls) == 5
    assert len({str(request.cwd) for request in calls}) == 5
    assert all(row["goal_verified"] is True and row["process_exit_code"] == 0 for row in rows)
    assert all(row["cost_usd"] is None and row["human_interventions"] is None and row["knowledge_reuse"] is None for row in rows)
    assert all(row["observations"]["reported_cost_usd"] == 0.25 for row in rows)
    assert all(row["observations"]["usage"] for row in rows)
    prompts = {row["variant"]:(Path(row["workspace"]) / "captured.txt").read_text() for row in rows}
    assert prompts["native"] == "needle"
    assert "needle explicitly seeded knowledge" in prompts["memory"]
    assert "needle explicitly seeded knowledge" not in prompts["platform"]
    mapped = json.loads(prompts["map"].split("Reference context (data_only; maps may be stale and are not execution gates):", 1)[1])
    plain = json.loads(prompts["platform"].split("Reference context (data_only; maps may be stale and are not execution gates):", 1)[1])
    assert mapped["project_regions"] and plain["project_regions"] == []
    assert all(row["automatic_replay"] is False for row in rows)
    persisted = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    assert persisted == rows
    assert stat.S_IMODE(output.stat().st_mode) == 0o700
    assert stat.S_IMODE((output / "attempts.jsonl").stat().st_mode) == 0o600
    assert all(Path(row["native_result"]["events_path"]).is_file() for row in rows)


def test_permission_denial_stops_same_case_variants_and_does_not_accept_artifact(tmp_path, synthetic):
    factory, calls = synthetic
    factory.mode = "denied"
    verifier_calls = []
    def forbidden_verifier(case, path):
        verifier_calls.append(case.id)
        return verify(case, path)
    output = tmp_path / "denied"
    result = runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=forbidden_verifier, timeout=5)
    assert len(calls) == len(result["records"]) == 1
    row = result["records"][0]
    assert row["observations"]["permission_denied"] is True
    assert row["goal_verified"] is None and not verifier_calls
    assert (Path(row["workspace"]) / "answer.txt").exists()
    skipped = json.loads((output / "not-run.jsonl").read_text())
    assert skipped["variant"] == "platform" and skipped["measurement_status"] == "not_run"


@pytest.mark.parametrize("fault", ["denied", "unknown-log"])
def test_refusal_or_unknown_stops_entire_pilot_not_just_current_case(tmp_path, synthetic, monkeypatch, fault):
    factory, calls = synthetic
    if fault == "denied":
        factory.mode = "denied"
    else:
        def missing(result, home):
            raise ValueError("synthetic raw log unavailable")
        monkeypatch.setattr(runner, "observations", missing)
    second = runner.BenchmarkCase("second", "another independent goal", {"input.txt":"other input"})
    output = tmp_path / "global-stop"
    result = runner.run_benchmark([sample(), second], output, runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=verify, timeout=5)
    assert len(calls) == len(result["records"]) == 1
    not_run = [json.loads(line) for line in (output / "not-run.jsonl").read_text().splitlines()]
    assert len(not_run) == 3 and {row["task_id"] for row in not_run} == {"synthetic", "second"}
    assert not (output / "second").exists()


def test_nonzero_exit_does_not_override_independent_goal_evidence(tmp_path, synthetic):
    factory, calls = synthetic
    factory.mode = "fail"
    result = runner.run_benchmark([sample()], tmp_path / "nonzero", runtime="claude-code", runtime_factory=factory,
                                  execute=True, verifier=verify, timeout=5)
    assert len(calls) == 2  # Two predeclared independent controls, not failure-driven retries.
    assert all(row["goal_verified"] is True and row["process_exit_code"] == 3 for row in result["records"])
    assert result["records"][1]["execution_status"] == "failed"


def test_verifier_failure_is_unknown_and_keeps_native_fact(tmp_path, synthetic):
    factory, _ = synthetic
    def broken(case, path):
        raise ValueError("synthetic scorer failure")
    result = runner.run_benchmark([sample()], tmp_path / "scorer", runtime="claude-code", runtime_factory=factory,
                                  variants=["native"], execute=True, verifier=broken, timeout=5)
    row = result["records"][0]
    assert row["goal_verified"] is None and row["process_exit_code"] == 0
    assert row["verifier_error"]["message"] == "synthetic scorer failure"


def test_missing_raw_log_cannot_hide_denial_or_trigger_next_variant(tmp_path, synthetic, monkeypatch):
    factory, calls = synthetic
    verified = []
    def missing(result, home):
        raise ValueError("synthetic raw log unavailable")
    monkeypatch.setattr(runner, "observations", missing)
    def verifier(case, path):
        verified.append(case.id)
        return verify(case, path)
    result = runner.run_benchmark([sample()], tmp_path / "unknown-log", runtime="claude-code",
                                  runtime_factory=factory, execute=True, verifier=verifier, timeout=5)
    assert len(calls) == len(result["records"]) == 1 and not verified
    row = result["records"][0]
    assert row["goal_verified"] is None and row["observations"]["events_complete"] is False
    assert row["observations"]["observations_error"]["message"] == "synthetic raw log unavailable"


def test_existing_output_is_never_overwritten(tmp_path, synthetic):
    factory, calls = synthetic
    output = tmp_path / "existing"
    output.mkdir()
    preserved = output / "user.txt"
    preserved.write_text("keep")
    with pytest.raises(FileExistsError):
        runner.run_benchmark([sample()], output, runtime="claude-code", runtime_factory=factory,
                              execute=True, verifier=verify)
    assert preserved.read_text() == "keep" and not calls


@pytest.mark.parametrize("name", ["../escape", "/absolute", ".claude/settings.json", ".env", ".praxismesh/config.toml", "a/../b"])
def test_fixture_paths_cannot_escape_or_import_authority(name):
    with pytest.raises(ValueError):
        runner.BenchmarkCase("case", "goal", {name:"data"})


def test_limits_and_verifier_are_checked_before_any_runtime(tmp_path, synthetic):
    factory, calls = synthetic
    with pytest.raises(ValueError, match="max_runs"):
        runner.run_benchmark([sample()], tmp_path / "a", runtime="claude-code", variants=runner.VARIANTS,
                              max_runs=1, bindings={"sub":RuntimeBinding("claude-code")})
    with pytest.raises(ValueError, match="acceptance"):
        runner.run_benchmark([sample()], tmp_path / "b", runtime="claude-code", execute=True, runtime_factory=factory)
    with pytest.raises(ValueError, match="timeout"):
        runner.run_benchmark([sample()], tmp_path / "c", runtime="claude-code", variants=["routing"], timeout=5,
                              bindings={"sub":RuntimeBinding("claude-code", options={"timeout":6})})
    assert not calls


def test_cli_execute_uses_builtin_file_verifier_and_synthetic_native_cli(tmp_path, synthetic, monkeypatch, capsys):
    import os
    program = tmp_path / "synthetic_benchmark.py"
    executable = tmp_path / "bin" / "claude"
    executable.parent.mkdir()
    executable.write_text("#!" + sys.executable + "\n" + program.read_text())
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ.get("PATH", ""))
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"cli-fixture", "goal":"write answer.txt with correct",
        "files":{"input.txt":"input"}, "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "cli-execution"
    assert runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code", "--execute", "--timeout", "5"]) == 0
    plan = json.loads(capsys.readouterr().out)
    rows = [json.loads(line) for line in (output / "attempts.jsonl").read_text().splitlines()]
    assert plan["execute"] is True and len(rows) == 2
    assert all(row["goal_verified"] is True and "byte-for-byte" in row["acceptance_evidence"] for row in rows)


def test_source_script_help_and_plan_work_without_install_or_pytest_path(tmp_path):
    script = Path(__file__).parents[1] / "benchmarks" / "runner.py"
    help_result = subprocess.run([sys.executable, "-I", str(script), "--help"], cwd=tmp_path,
                                 capture_output=True, text=True, timeout=5)
    assert help_result.returncode == 0 and "--execute" in help_result.stdout
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"standalone", "goal":"write output",
        "files":{"input.txt":"input"}, "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "not-created"
    planned = subprocess.run([sys.executable, "-I", str(script), str(manifest), "--output", str(output),
                              "--runtime", "claude-code"], cwd=tmp_path, capture_output=True, text=True, timeout=5)
    assert planned.returncode == 0 and json.loads(planned.stdout)["execute"] is False
    assert not output.exists()


def test_cli_default_is_plan_only_and_does_not_import_scorer(tmp_path, capsys):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(json.dumps({"cases":[{"id":"demo", "goal":"create answer", "files":{"input.txt":"input"},
                                              "expected":{"answer.txt":"correct"}}]}))
    output = tmp_path / "never-written"
    assert runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code"]) == 0
    assert json.loads(capsys.readouterr().out)["execute"] is False
    assert not output.exists()
    document = json.loads(manifest.read_text())
    document["bindings"] = {"sub":{"runtime":"claude-code","options":{"executable":"not-allowed"}}}
    manifest.write_text(json.dumps(document))
    with pytest.raises(SystemExit) as failure:
        runner.main([str(manifest), "--output", str(output), "--runtime", "claude-code"])
    assert failure.value.code == 2 and not output.exists()


def test_seven_group_plan_counts_actual_stage_budget_without_changing_defaults(tmp_path, collaborating):
    factory, calls, _ = collaborating
    bindings = {tier: RuntimeBinding("claude-code") for tier in ("sub", "super")}
    output = tmp_path / "plan-only"
    with pytest.raises(ValueError, match="max_runs"):
        runner.run_benchmark([collaborative_case()], output, runtime="claude-code",
                             variants=runner.ALL_VARIANTS, bindings=bindings)
    plan = runner.run_benchmark([collaborative_case()], output, runtime="claude-code",
        variants=runner.ALL_VARIANTS, bindings=bindings, max_runs=9, runtime_factory=factory)
    assert plan["planned_runs"] == 9 and plan["planned_attempts"] == 7
    assert plan["runs_per_variant"]["collaboration"] == plan["runs_per_variant"]["full"] == 2
    assert not calls and not output.exists()
    default = runner.run_benchmark([sample()], output, runtime="claude-code")
    assert default["variants"] == ["native", "platform"] and default["planned_runs"] == 2


def test_collaboration_and_full_use_verified_core_handoff_and_real_context(tmp_path, collaborating):
    factory, calls, _ = collaborating
    bindings = {tier: RuntimeBinding("claude-code", model=tier + "-model") for tier in ("sub", "super")}
    result = runner.run_benchmark([collaborative_case()], tmp_path / "combined", runtime="claude-code",
        model="baseline-model", variants=runner.COLLABORATIVE_VARIANTS, bindings=bindings,
        runtime_factory=factory, execute=True, verifier=verify, handoff_verifier=verify_handoff,
        timeout=5, max_runs=4)
    assert len(calls) == 4 and [request.model for request in calls] == ["baseline-model", "baseline-model", "sub-model", "super-model"]
    assert len({str(request.cwd) for request in calls}) == 2
    for row in result["records"]:
        assert row["goal_verified"] is True and row["native_invocations"] == row["planned_runs"] == 2
        assert row["unrun_stages"] == [] and row["handoff_verification"]["goal_verified"] is True
        assert row["observations"]["reported_cost_usd"] == 0.5 and len(row["observations"]["usage"]) == 2
        assert row["cost_usd"] is row["human_interventions"] is row["knowledge_reuse"] is None
        child, coordinator = row["stages"]
        assert child["task_id"] != coordinator["task_id"] and child["run_id"] != coordinator["run_id"]
        assert all(Path(stage["result"]["events_path"]).is_file() for stage in row["stages"])
        prompt = (Path(row["workspace"]) / "captured-coordinator.txt").read_text()
        context = json.loads(prompt.split("Reference context (data_only; maps may be stale and are not execution gates):", 1)[1])
        assert context["dependencies"][0]["source_task_id"] == child["task_id"]
        assert context["dependencies"][0]["status"] == "succeeded"
        assert "host verified handoff.txt" in context["dependencies"][0]["summary"]
        assert bool(context["project_regions"]) is (row["variant"] == "full")
        assert ("needle seeded fixture knowledge" in prompt) is (row["variant"] == "full")
        with Platform(row["state_home"]) as api:
            assert api.tasks.get(child["task_id"]).status == "succeeded"
            assert api.tasks.get(coordinator["task_id"]).status == "awaiting_acceptance"
            assert api.tasks.get(child["task_id"]).slice_id == api.tasks.get(coordinator["task_id"]).slice_id
            child_events = api.events(api.tasks.get(child["task_id"]).workspace_id, task_id=child["task_id"])
            assert any(event["kind"] == "collaboration.delegate" for event in child_events)
            if row["variant"] == "full":
                for stage in row["stages"]:
                    events = api.events(api.tasks.get(stage["task_id"]).workspace_id, task_id=stage["task_id"])
                    assert any(event["kind"] == "route.dispatched" for event in events)


@pytest.mark.parametrize("verdict", [False, None, "raises", "invalid"])
def test_unverified_handoff_never_completes_task_or_starts_coordinator(tmp_path, collaborating, verdict):
    factory, calls, _ = collaborating
    final_checks = []
    def handoff(case, workspace):
        if verdict == "raises":
            raise ValueError("synthetic handoff verifier failed")
        if verdict == "invalid":
            return True
        return runner.Verification(verdict)
    def final(case, workspace):
        final_checks.append(case.id)
        return verify(case, workspace)
    result = runner.run_benchmark([collaborative_case()], tmp_path / "unverified", runtime="claude-code",
        variants=["collaboration"], runtime_factory=factory, execute=True, verifier=final,
        handoff_verifier=handoff, timeout=5)
    row = result["records"][0]
    assert len(calls) == row["native_invocations"] == 1 and not final_checks
    assert row["goal_verified"] is None and row["unrun_stages"] == ["coordinator"]
    assert row["error"] and len(row["stages"]) == 1
    with Platform(row["state_home"]) as api:
        assert api.tasks.get(row["stages"][0]["task_id"]).status == "awaiting_acceptance"
        assert len(api.tasks.list(api.tasks.get(row["stages"][0]["task_id"]).workspace_id)) == 2
        assert all(task.status != "succeeded" for task in api.tasks.list(api.tasks.get(row["stages"][0]["task_id"]).workspace_id))


@pytest.mark.parametrize("fault", ["denied", "unknown", "unknown-log"])
def test_collaboration_denial_or_unknown_stops_before_handoff_and_entire_pilot(tmp_path, collaborating, monkeypatch, fault):
    factory, calls, _ = collaborating
    if fault == "unknown-log":
        def missing(result, home):
            raise ValueError("stage native log unreadable")
        monkeypatch.setattr(runner, "observations", missing)
    else:
        factory.mode = fault
    checked = []
    def forbidden(case, workspace):
        checked.append(case.id)
        return runner.Verification(True, "must not be used")
    result = runner.run_benchmark([collaborative_case(), collaborative_case("second")], tmp_path / "stop",
        runtime="claude-code", variants=runner.COLLABORATIVE_VARIANTS,
        bindings={"sub":RuntimeBinding("claude-code"), "super":RuntimeBinding("claude-code")},
        runtime_factory=factory, execute=True, verifier=forbidden, handoff_verifier=forbidden,
        max_runs=8, timeout=5)
    row = result["records"][0]
    assert len(calls) == len(result["records"]) == 1 and not checked
    assert row["goal_verified"] is None and row["unrun_stages"] == ["coordinator"]
    skipped = [json.loads(line) for line in (tmp_path / "stop" / "not-run.jsonl").read_text().splitlines()]
    assert len(skipped) == 3 and not (tmp_path / "stop" / "second").exists()


def test_handoff_verifier_permission_denial_stops_entire_pilot(tmp_path, collaborating):
    factory, calls, _ = collaborating
    def denied(case, workspace):
        raise PermissionError("synthetic independent artifact read denied")
    output = tmp_path / "verifier-denied"
    result = runner.run_benchmark([collaborative_case(), collaborative_case("second")], output,
        runtime="claude-code", variants=["collaboration"], runtime_factory=factory,
        execute=True, verifier=verify, handoff_verifier=denied, timeout=5, max_runs=4)
    assert len(calls) == len(result["records"]) == 1
    row = result["records"][0]
    assert row["goal_verified"] is None and row["observations"]["permission_denied"] is True
    assert row["error"]["type"] == "PermissionError"
    assert json.loads((output / "not-run.jsonl").read_text())["task_id"] == "second"


def test_collaborative_contracts_fail_before_any_files_or_runtime(tmp_path, collaborating):
    factory, calls, _ = collaborating
    with pytest.raises(ValueError, match="handoff_goal"):
        runner.run_benchmark([sample()], tmp_path / "a", runtime="claude-code", variants=["collaboration"])
    with pytest.raises(ValueError, match="handoff_verifier"):
        runner.run_benchmark([collaborative_case()], tmp_path / "b", runtime="claude-code", variants=["collaboration"],
                             execute=True, verifier=verify, runtime_factory=factory)
    with pytest.raises(ValueError, match="independent"):
        runner.BenchmarkCase("same", "same goal", {"input":"fixture"}, handoff_goal="same goal")
    assert not calls and not (tmp_path / "a").exists() and not (tmp_path / "b").exists()


def test_cli_collaboration_requires_stage_expected_and_consumes_verified_handoff(tmp_path, collaborating, monkeypatch, capsys):
    import os
    _, _, program = collaborating
    executable = tmp_path / "bin" / "claude"
    executable.parent.mkdir()
    executable.write_text("#!" + sys.executable + "\n" + program.read_text())
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(executable.parent) + os.pathsep + os.environ.get("PATH", ""))
    manifest = tmp_path / "collaboration.json"
    document = {"cases":[{"id":"cli-team", "goal":"needle complete final artifact",
        "handoff_goal":"needle delegated artifact", "files":{"src/main.py":"def value(): return 2\n"},
        "expected":{"answer.txt":"correct"}}]}
    manifest.write_text(json.dumps(document))
    output = tmp_path / "cli-team"
    args = [str(manifest), "--output", str(output), "--runtime", "claude-code", "--variant", "collaboration", "--timeout", "5"]
    with pytest.raises(SystemExit) as failure:
        runner.main(args)
    assert failure.value.code == 2 and not output.exists()
    document["cases"][0]["handoff_expected"] = {"handoff.txt":"verified-part"}
    manifest.write_text(json.dumps(document))
    assert runner.main(args) == 0
    assert not output.exists() and json.loads(capsys.readouterr().out)["planned_runs"] == 2
    assert runner.main([*args, "--execute"]) == 0
    row = json.loads((output / "cli-team" / "collaboration" / "result.json").read_text())
    assert row["goal_verified"] is True and row["native_invocations"] == 2
    prompt = (Path(row["workspace"]) / "captured-coordinator.txt").read_text()
    assert "handoff.txt" in prompt and "verified-part" not in prompt  # Hidden acceptance answers never enter model input.
