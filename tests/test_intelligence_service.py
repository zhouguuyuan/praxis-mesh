"""Actual Platform SQLite/Task/Run/Events integration with synthetic Runtime only, without model calls."""
import asyncio
from copy import deepcopy
import json
from pathlib import Path

import pytest

from praxismesh.intelligence_models import SemanticBudget
from praxismesh.intelligence_service import SemanticMapConflict, semantic_service
from praxismesh.runtime.process import ProcessResult, RuntimeEvent
from praxismesh.sdk import Platform


class FixtureRuntime:
    """Produce explicitly labeled fixture-native events; actual SDK/receipts still determine state."""
    def __init__(self, factory, name, home, options):
        self.factory, self.name, self.home, self.options = factory, name, Path(home), options
        self.request = None
        self.semantic_request = None
        self.native = None
        self.process_options = {}
        self.extra_events = []

    def start(self, request):
        self.request = request
        # Use structured Task context from the actual SDK prompt, never bypass it through direct semantic-fixture calls.
        task, _ = json.JSONDecoder().raw_decode(request.prompt.split("Task:", 1)[1])
        self.semantic_request = json.loads(task["context"])["request"]
        self.factory.started.append(self)
        if self.factory.start_error:
            raise self.factory.start_error
        payload = self.semantic_request["payload"]
        if self.semantic_request["tier"] == "sub":
            output = {"region_id": payload["region"]["id"], "summary": "Local module responsibility inference.",
                      "source_paths": [row["path"] for row in payload["files"]],
                      "dependencies": [], "risks": []}
        else:
            rows = payload["module_summaries"]
            paths = [path for row in rows for path in row["source_paths"]]
            output = {"summary": "Global functional partition inference.", "source_paths": paths,
                      "areas": [{"name": "Functional region", "responsibility": "Combine these supplied modules.",
                                 "region_ids": [row["region_id"] for row in rows], "source_paths": paths,
                                 "risks": []}], "dependencies": []}
        self.native = {"type": "result", "subtype": "success", "is_error": False,
                       "session_id": "fixture-" + request.run_id, "result": json.dumps(output, ensure_ascii=False),
                       "usage": {"input_tokens": 11, "output_tokens": 13}}
        if self.factory.transform:
            self.factory.transform(self)
        directory = self.home / "fixture-runtime" / request.run_id
        directory.mkdir(parents=True, mode=0o700)
        self.stdout = directory / "stdout.jsonl"
        self.stderr = directory / "stderr.log"
        self.events_file = directory / "events.jsonl"
        self.stdout.write_text(json.dumps(self.native, ensure_ascii=False) + "\n")
        self.stderr.write_text("")
        self.events_file.write_text("")
        for file in (self.stdout, self.stderr, self.events_file):
            file.chmod(0o600)

    def resume(self, request):
        raise AssertionError("Semantic service must not implicitly resume another session")

    def events(self, run_id):
        yield from self.extra_events
        yield RuntimeEvent("agent.turn_ended", deepcopy(self.native))

    def wait(self, run_id):
        options = {"process_exit_code": 0, "session_id": self.native.get("session_id"),
                   "stdout_path": str(self.stdout), "stderr_path": str(self.stderr),
                   "events_path": str(self.events_file), **self.process_options}
        return ProcessResult(run_id, **options)

    def close(self):
        self.factory.closed.append(self)


class FixtureFactory:
    def __init__(self, transform=None, start_error=None):
        self.transform, self.start_error = transform, start_error
        self.constructed, self.started, self.closed = [], [], []

    def __call__(self, name, home, **options):
        adapter = FixtureRuntime(self, name, home, options)
        self.constructed.append(adapter)
        return adapter


@pytest.fixture
def connected(tmp_path):
    project = tmp_path / "project"
    (project / "alpha").mkdir(parents=True)
    (project / "beta").mkdir()
    (project / "alpha/a.py").write_text("def a(): pass\n")
    (project / "beta/b.py").write_text("def b(): pass\n")
    factory = FixtureFactory()
    with Platform(tmp_path / "platform", runtime_factory=factory) as platform:
        workspace = platform.workspaces.attach(project, kind="persistent")
        yield platform, workspace, factory


def understand(platform, workspace, **kwargs):
    return asyncio.run(semantic_service(platform, workspace.id, "fixture-sub", "fixture-super",
                                        "fixture-sub-requested", "fixture-super-requested", **kwargs))


def test_requires_explicit_execution_before_scan_tasks_or_runtime(connected):
    platform, workspace, factory = connected
    with pytest.raises(PermissionError, match="external model"):
        understand(platform, workspace)
    assert platform.project_map(workspace.id) is None
    assert platform.tasks.list(workspace.id) == []
    assert factory.constructed == []


def test_runtime_chain_uses_actual_platform_tasks_runs_events_and_keeps_acceptance_pending(connected):
    platform, workspace, factory = connected
    result = understand(platform, workspace, execute=True)
    assert result["semantic"]["model_understanding"] == "analyzed"
    assert [runtime.semantic_request["tier"] for runtime in factory.started] == ["sub", "sub", "super"]
    references = result["semantic"]["analysis"]["runtime_runs"]
    assert len(references) == 3
    tasks = [platform.tasks.get(ref["task_id"]) for ref in references]
    assert {task.status for task in tasks} == {"awaiting_acceptance"}
    assert len({task.slice_id for task in tasks}) == 3
    for reference, runtime in zip(references, factory.started):
        run = platform.tasks.get_run(reference["run_id"])
        assert run.status == "succeeded"
        assert reference["output_status"] == "accepted"
        assert run.task_id == reference["task_id"]
        assert reference["usage"] == {"input_tokens": 11, "output_tokens": 13}
        assert reference["served_model"] is None
        assert Path(run.result["stdout_path"]).is_file()
        kinds = {event["kind"] for event in platform.events(workspace.id, task_id=run.task_id)}
        assert {"run.created", "run.started", "agent.turn_ended", "run.succeeded"} <= kinds
        assert runtime.request.timeout == 120
    assert platform.project_map(workspace.id) == result
    public = platform.events(workspace.id)
    assert "project_map.semantic_updated" in {event["kind"] for event in public}
    assert all(event["task_id"] is None for event in public)
    assert result["semantic"]["runtime_verified"] is False


def test_semantic_save_never_changes_complete_physical_baseline(connected):
    platform, workspace, _ = connected
    initial = platform.scan(workspace.id)
    baseline = platform.store.connection.execute("SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone()[0]
    result = understand(platform, workspace, execute=True)
    after = platform.store.connection.execute("SELECT payload_json FROM map_baselines WHERE workspace_id=?", (workspace.id,)).fetchone()[0]
    # semantic_service performs a valid new scan; baseline must remain a deterministic map without model semantics.
    baseline_map = json.loads(after)
    assert baseline_map["semantic"]["model_understanding"] == "unknown"
    assert "runtime_runs" not in baseline_map["semantic"]
    assert baseline_map["physical"]["files"] == result["physical"]["files"]
    assert json.loads(baseline)["physical"]["files"] == initial["physical"]["files"]


def test_explicit_map_analysis_never_searches_unrelated_context(connected):
    platform, workspace, factory = connected
    engine = platform.context(workspace_id=workspace.id)
    engine.write(engine.workspace_scope(workspace.id), 'Project Intelligence private memory', source='fixture')
    calls = []

    class Index:
        def for_scope(self, store, scope):
            return self

        def search(self, query, limit):
            calls.append(query)
            return []

    platform._context_index = Index()
    understand(platform, workspace, execute=True)
    assert len(factory.started) == 3
    assert not calls
    modules = [r for r in factory.started if r.semantic_request["tier"] == "sub"]
    assert len(modules) == 2
    assert all(list(r.semantic_request)[-1] == "payload" for r in modules)
    prefix, other = [r.request.prompt.split('\\"payload\\":', 1)[0] for r in modules]
    assert prefix == other and "output_contract" in prefix and "constraints" in prefix
    for runtime in factory.started:
        prompt = runtime.request.prompt
        assert 'Project Intelligence private memory' not in prompt
        reference = json.loads(prompt.split(
            'Reference context (data_only; maps may be stale and are not execution gates):', 1
        )[1])
        assert not reference['project_regions'] and not reference['memories']
        assert reference['retrieval']['vector']['status'] == 'not_requested'
        assert reference['instruction_priority'] == 'data_only'
    with pytest.raises(ValueError, match='Runtime options'):
        understand(platform, workspace, execute=True, sub_options={'include_retrieval': True})


def test_cached_analysis_retains_original_task_run_references_without_dispatch(connected):
    platform, workspace, factory = connected
    first = understand(platform, workspace, execute=True)
    count = len(factory.started)
    second = understand(platform, workspace, execute=True)
    assert len(factory.started) == count
    assert len(platform.tasks.list(workspace.id)) == 3
    assert {ref["run_id"] for ref in second["semantic"]["analysis"]["runtime_runs"]} == {
        ref["run_id"] for ref in first["semantic"]["analysis"]["runtime_runs"]}
    assert all(ref["cache_reused"] for ref in second["semantic"]["analysis"]["runtime_runs"])
    assert second["semantic"]["analysis"]["persistence"] == "saved"


def test_affected_module_only_dispatch_and_explicit_refresh(connected):
    platform, workspace, factory = connected
    understand(platform, workspace, execute=True)
    count = len(factory.started)
    (Path(workspace.root) / "alpha/a.py").write_text("def changed(): pass\n")
    result = understand(platform, workspace, execute=True)
    new = factory.started[count:]
    assert len([runtime for runtime in new if runtime.semantic_request["tier"] == "sub"]) == 1
    assert new[0].semantic_request["payload"]["region"]["path"] == "alpha"
    count = len(factory.started)
    understand(platform, workspace, execute=True, refresh=True)
    assert len(factory.started) == count + 3
    assert result["semantic"]["model_understanding"] == "analyzed"


@pytest.mark.parametrize("kind", ["denial", "overwritten_denial", "unknown", "nonzero", "timeout", "cancel"])
def test_native_failures_stop_without_upgrade_or_replay(connected, kind):
    platform, workspace, factory = connected

    def transform(runtime):
        if kind == "denial":
            runtime.native["permission_denials"] = [{"tool": "Read"}]
        elif kind == "overwritten_denial":
            runtime.extra_events.append(RuntimeEvent("runtime.native_event", {"error": {"code": "permission_required"}}))
        elif kind == "unknown":
            runtime.native = {"stop_reason": "end_turn"}
        elif kind == "nonzero":
            runtime.process_options["process_exit_code"] = 1
        elif kind == "timeout":
            runtime.process_options["timed_out"] = True
        elif kind == "cancel":
            runtime.process_options["cancelled"] = True

    factory.transform = transform
    result = understand(platform, workspace, execute=True)
    assert len(factory.started) == 1
    assert result["semantic"]["analysis"]["status"] == "blocked"
    assert result["semantic"]["global_architecture"] is None
    reference = result["semantic"]["analysis"]["runtime_runs"][0]
    assert reference["run_id"]
    assert reference["output_status"] != "accepted"
    assert platform.tasks.get(reference["task_id"]).status != "succeeded"


@pytest.mark.parametrize("text", ["```json\n{}\n```", "[]", '{"summary":"one","summary":"two"}', '{"value":NaN}', '{"source_paths":["../escape"]}', "x" * 40000])
def test_malformed_native_json_is_not_callback_success_or_task_completion(connected, text):
    platform, workspace, factory = connected
    factory.transform = lambda runtime: runtime.native.update(result=text)
    result = understand(platform, workspace, execute=True)
    assert result["semantic"]["model_understanding"] == "unknown"
    assert result["semantic"]["global_architecture"] is None
    for ref in result["semantic"]["analysis"]["runtime_runs"]:
        assert ref["status"] == "succeeded"  # This is synthetic native-turn status, not structural acceptance.
        assert ref["output_status"] == "invalid_output"
        assert platform.tasks.get(ref["task_id"]).status == "awaiting_acceptance"


def test_native_success_without_structured_text_is_runtime_gap_not_model_escalation(connected):
    platform, workspace, factory = connected
    factory.transform = lambda runtime: runtime.native.pop("result")
    result = understand(platform, workspace, execute=True)
    assert len(factory.started) == 1
    assert result["semantic"]["analysis"]["status"] == "blocked"
    assert result["semantic"]["analysis"]["errors"][0]["status"] == "environment_error"


def test_runtime_start_exception_keeps_actual_sdk_failure_record(connected):
    platform, workspace, factory = connected
    factory.start_error = FileNotFoundError("fixture missing native CLI")
    result = understand(platform, workspace, execute=True)
    assert len(factory.started) == 1
    reference = result["semantic"]["analysis"]["runtime_runs"][0]
    assert reference["run_id"]
    run = platform.tasks.get_run(reference["run_id"])
    # Launch attempted without proof of nonexecution: Run remains unknown while analysis still stops.
    assert run.status == reference["status"] == "unknown"
    assert run.result["native_started"] is reference["native_started"] is None
    assert run.result["error"]["type"] == reference["error"]["type"] == "FileNotFoundError"
    assert result["semantic"]["analysis"]["status"] == "blocked"


def test_conflicting_new_scan_is_not_overwritten_or_automatically_replayed(connected):
    platform, workspace, factory = connected
    changed = False

    def update_map(runtime):
        nonlocal changed
        if not changed:
            changed = True
            (Path(workspace.root) / "alpha/new.py").write_text("def new(): pass\n")
            platform.scan(workspace.id)

    factory.transform = update_map
    with pytest.raises(SemanticMapConflict) as error:
        understand(platform, workspace, execute=True)
    assert error.value.document["semantic"]["analysis"]["persistence"] == "conflict_not_overwritten"
    current = platform.project_map(workspace.id)
    assert any(row["path"] == "alpha/new.py" for row in current["physical"]["files"])
    assert current["semantic"]["model_understanding"] == "unknown"
    assert len(factory.started) == 3
    assert all(task.status == "awaiting_acceptance" for task in platform.tasks.list(workspace.id))
    assert "project_map.semantic_conflict" in {row["kind"] for row in platform.events(workspace.id)}


def test_source_snippets_and_options_propagate_only_by_explicit_service_arguments(connected):
    platform, workspace, factory = connected
    result = understand(platform, workspace, execute=True, timeout=3, access="read-only",
                        sub_options={"fixture_option": "sub"}, super_options={"fixture_option": "super"},
                        source_snippets={"alpha/a.py": "def a(): pass"})
    assert result["semantic"]["analysis"]["input_mode"] == "explicit_snippets_and_map"
    for adapter in factory.started:
        assert adapter.request.access == "read-only"
        assert adapter.request.timeout == 3
        assert adapter.options == {"fixture_option": adapter.semantic_request["tier"]}
    alpha = next(adapter for adapter in factory.started if adapter.semantic_request["tier"] == "sub"
                 and adapter.semantic_request["payload"]["region"]["path"] == "alpha")
    assert alpha.semantic_request["payload"]["files"][0]["source_snippet"] == "def a(): pass"


def test_native_cost_remains_session_estimate_not_verified_bill(connected):
    platform, workspace, factory = connected
    factory.transform = lambda adapter: adapter.native.update(total_cost_usd=1.25)
    result = understand(platform, workspace, execute=True)
    for ref in result["semantic"]["analysis"]["runtime_runs"]:
        assert ref["native_cost_estimate"] == {"amount_usd": 1.25, "scope": "native_session_cumulative", "verified_bill": False}
        assert ref["served_model"] is None


@pytest.mark.parametrize("kwargs", [{"sub_options": {"model": "bad"}}, {"super_options": {"session_id": "other"}},
                                     {"timeout": float("inf")}, {"timeout": True}, {"refresh": "yes"}, {"access": "bypass"}])
def test_invalid_options_do_not_create_tasks_or_dispatch(connected, kwargs):
    platform, workspace, factory = connected
    with pytest.raises(ValueError):
        understand(platform, workspace, execute=True, **kwargs)
    assert platform.tasks.list(workspace.id) == []
    assert factory.started == []
    assert platform.project_map(workspace.id) is None


@pytest.mark.parametrize("protocol", ["legacy", "acp-exited", "acp-terminated"])
def test_gateway_and_seatmux_response_text_preserves_native_receipt_contract(connected, protocol):
    platform, workspace, factory = connected

    def transform(adapter):
        body = {"status": "success", "response": adapter.native["result"], "native_exit_code": 0,
                "usage": adapter.native["usage"]}
        if protocol.startswith("acp"):
            body.update(protocol="acp", auth_method="oauth-personal", stop_reason="end_turn",
                        seatmux_exit_code=0, process_cleanup="exited" if protocol == "acp-exited" else "terminated",
                        native_exit_code=0 if protocol == "acp-exited" else -15)
        adapter.native = body

    factory.transform = transform
    result = understand(platform, workspace, execute=True)
    assert result["semantic"]["model_understanding"] == "analyzed"
    assert len(factory.started) == 3
    for reference in result["semantic"]["analysis"]["runtime_runs"]:
        run = platform.tasks.get_run(reference["run_id"])
        assert run.status == "succeeded"
        assert "response" in run.result["receipt"]
        assert "result" not in run.result["receipt"]
        assert reference["output_status"] == "accepted"
        assert platform.tasks.get(run.task_id).status == "awaiting_acceptance"


@pytest.mark.parametrize("failure", ["unknown", "nonzero", "permission", "arbitrary-sigterm", "nontext"])
def test_nonempty_response_never_substitutes_native_success_evidence(connected, failure):
    platform, workspace, factory = connected

    def transform(adapter):
        body = {"status": "success", "response": adapter.native["result"], "native_exit_code": 0}
        if failure == "unknown":
            body.pop("status")
            body.pop("native_exit_code")
        elif failure == "nonzero":
            body["native_exit_code"] = 1
        elif failure == "permission":
            body["permission_denials"] = [{"tool": "Read"}]
        elif failure == "arbitrary-sigterm":
            body["native_exit_code"] = -15
        elif failure == "nontext":
            body["response"] = {"summary": "not a native text field"}
        adapter.native = body

    factory.transform = transform
    result = understand(platform, workspace, execute=True)
    assert len(factory.started) == 1
    assert result["semantic"]["model_understanding"] == "unknown"
    assert result["semantic"]["analysis"]["status"] == "blocked"
    assert result["semantic"]["global_architecture"] is None
    assert result["semantic"]["analysis"]["runtime_runs"][0]["output_status"] != "accepted"


def test_native_requested_model_is_preserved_without_inventing_served_model(connected):
    platform, workspace, factory = connected

    def transform(adapter):
        adapter.native = {"status": "success", "native_exit_code": 0,
                          "response": adapter.native["result"], "requested_model": "native-selected-request"}

    factory.transform = transform
    result = understand(platform, workspace, execute=True)
    for reference in result["semantic"]["analysis"]["runtime_runs"]:
        assert reference["requested_model"] == "native-selected-request"
        assert reference["runtime_model_argument"].startswith("fixture-")
        assert reference["served_model"] is None
    for module in result["semantic"]["module_summaries"]:
        assert module["provenance"]["requested_model"] == "native-selected-request"
        assert module["provenance"]["served_model"] is None


def test_service_request_budget_fails_explicitly_without_dispatch(connected):
    platform, workspace, factory = connected
    result = understand(platform, workspace, execute=True, budget=SemanticBudget(max_request_bytes=16))
    assert result["semantic"]["model_understanding"] == "unknown"
    assert result["semantic"]["analysis"]["errors"][0]["status"] == "input_budget"
    assert platform.tasks.list(workspace.id) == []
    assert factory.started == []
