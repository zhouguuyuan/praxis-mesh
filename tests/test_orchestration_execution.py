"""Task → requirements → explicit binding → actual Platform/process, without model services."""
import json
import sys

import pytest

from praxismesh.orchestration import (Failure, ModelProfile, ProgramBinding, RuntimeBinding,
                                   TaskFeatures, execute_proposal)
from praxismesh.runtime.claude_code import ClaudeCodeRuntime
from praxismesh.sdk import Platform


@pytest.fixture
def case(tmp_path):
    source = tmp_path / "workspace"
    source.mkdir()
    script = tmp_path / "synthetic-native.py"
    script.write_text('''
import json,sys
from pathlib import Path
sys.stdin.read()
Path("artifact.txt").write_text("selected="+sys.argv[1])
failed=sys.argv[2]=="fail"
print(json.dumps({"type":"result","subtype":"error" if failed else "success","is_error":failed}))
raise SystemExit(1 if failed else 0)
''')
    calls = []
    class Synthetic(ClaudeCodeRuntime):
        def command(self, request):
            return [sys.executable, "-I", str(script), request.model or "native-default", self.mode]
    def factory(name, home, **options):
        calls.append((name, options))
        if options.get("fixture_raise"):
            raise OSError("synthetic unavailable")
        runtime = Synthetic(home, executable=sys.executable)
        runtime.mode = "fail" if options.get("fixture_failure") else "success"
        return runtime
    with Platform(tmp_path / "state", runtime_factory=factory) as api:
        workspace = api.workspaces.attach(source)
        task = api.tasks.create(workspace.id, "route synthetic task", acceptance=["artifact is valid"])
        yield api, workspace, task, source, calls


def bindings(**options):
    return {"sub": RuntimeBinding("claude-code", "sub-choice", options=options),
            "super": RuntimeBinding("claude-code", "super-choice", options=options)}


def route_events(api, workspace, task):
    return [event for event in api.events(workspace.id, task_id=task.id)
            if event["kind"].startswith("route.")]


@pytest.mark.parametrize("complexity,selected,tier", [("low","sub-choice","sub"), ("high","super-choice","super")])
def test_task_features_reach_one_real_platform_run_and_same_events(case, complexity, selected, tier):
    api, workspace, task, source, calls = case
    run = execute_proposal(api, task.id, TaskFeatures(complexity=complexity), bindings=bindings(timeout=5, private_marker="not-for-events"))
    assert (source / "artifact.txt").read_text() == "selected=" + selected
    assert run == api.tasks.get_run(run.id) and run.task_id == task.id
    assert len(calls) == len(api.tasks.runs(task.id)) == 1
    assert api.tasks.get(task.id).status != "succeeded"
    events = route_events(api, workspace, task)
    assert [event["kind"] for event in events] == ["route.proposed", "route.selected", "route.dispatched"]
    assert events[0]["payload"]["proposal"]["requirement"]["tier"] == tier
    assert events[1]["payload"]["fit_status"] == "unknown"
    assert events[-1]["run_id"] == run.id
    assert len({event["payload"]["route_id"] for event in events}) == 1
    assert "not-for-events" not in json.dumps(events)
    assert not any(event["kind"].startswith("route.") for event in api.events(workspace.id))


def test_deterministic_operation_uses_program_and_never_discovers_or_calls_runtime(case):
    api, workspace, task, source, calls = case
    class ForbiddenDiscovery:
        def model_profiles(self):
            pytest.fail("Deterministic work must not discover models")
    def operation():
        (source / "program.txt").write_text("deterministic artifact")
        return {"artifact":"program.txt"}
    run = execute_proposal(api, task.id, TaskFeatures(deterministic=True),
                           bindings={"deterministic":ProgramBinding("write-artifact", operation)},
                           discovery=ForbiddenDiscovery(), transport="gateway")
    assert not calls and (source / "program.txt").read_text() == "deterministic artifact"
    assert run.result["execution_kind"] == "in_process" and run.result["process_exit_code"] is None
    assert api.tasks.get(task.id).status != "succeeded"
    assert route_events(api, workspace, task)[-1]["run_id"] == run.id


def test_missing_required_tier_does_not_downgrade_or_make_fake_run(case):
    api, workspace, task, _, calls = case
    with pytest.raises(NotImplementedError, match="super"):
        execute_proposal(api, task.id, TaskFeatures(complexity="high"), bindings={"sub":bindings()["sub"]})
    assert not calls and not api.tasks.runs(task.id)
    assert route_events(api, workspace, task)[-1]["kind"] == "route.rejected"


@pytest.mark.parametrize("profile", [
    ModelProfile("profile", "sub", capabilities=set(), availability="available"),
    ModelProfile("profile", "sub", capabilities={"coding"}, availability="unavailable"),
    ModelProfile("profile", "super", capabilities={"coding"}, availability="available"),
])
def test_explicitly_incompatible_or_unavailable_binding_is_not_executed(case, profile):
    api, _, task, _, calls = case
    with pytest.raises(ValueError):
        features = TaskFeatures(required_capabilities={"coding"} if profile.tier == "sub" else set())
        execute_proposal(api, task.id, features,
                         bindings={"sub":RuntimeBinding("claude-code", profile_id="profile")}, profiles=[profile])
    assert not calls and not api.tasks.runs(task.id)


def test_explicit_profile_metadata_is_not_inferred_from_model_name(case):
    api, _, task, _, calls = case
    with pytest.raises(ValueError, match="profile_id"):
        execute_proposal(api, task.id, TaskFeatures(),
                         bindings={"sub":RuntimeBinding("claude-code", "same-name", profile_id="same-name")})
    assert not calls


@pytest.mark.parametrize("budget,price,with_profile", [(0.01,None,True), (0.001,1,True), (0.1,1,False)])
def test_unknown_or_excess_budget_is_not_silently_executed(case, budget, price, with_profile):
    api, _, task, _, calls = case
    profile = ModelProfile("priced", "sub", pricing=None if price is None else
                           {"input_per_million":price, "output_per_million":price}, availability="available")
    features = TaskFeatures(budget_usd=budget, estimated_input_tokens=1000, estimated_output_tokens=1000)
    expected = "Budget estimate unknown" if price is None or not with_profile else "capability/window/budget constraints"
    with pytest.raises(ValueError, match=expected):
        execute_proposal(api, task.id, features, bindings={"sub":RuntimeBinding("claude-code", profile_id="priced" if with_profile else None)}, profiles=[profile])
    assert not calls and not api.tasks.runs(task.id)


def test_known_budget_estimate_allows_one_dispatch_without_fabricating_actual_cost(case):
    api, workspace, task, _, calls = case
    profile = ModelProfile("priced", "sub", pricing={"input_per_million":1, "output_per_million":2}, availability="available")
    run = execute_proposal(api, task.id, TaskFeatures(budget_usd=0.01, estimated_input_tokens=1000, estimated_output_tokens=1000),
                           bindings={"sub":RuntimeBinding("claude-code", profile_id="priced")}, profiles=[profile])
    selected = next(event["payload"] for event in route_events(api, workspace, task) if event["kind"] == "route.selected")
    assert selected["estimated_cost_usd"] == pytest.approx(0.003) and len(calls) == 1
    assert "cost_usd" not in selected and "served_model" not in selected
    assert run.id == api.tasks.runs(task.id)[0].id


@pytest.mark.parametrize("allow", [False, True])
def test_capacity_upgrade_requires_existing_approval_and_never_retries(case, allow):
    api, _, task, source, calls = case
    features = TaskFeatures(history=(Failure("capacity", native_started=False, evidence="prestart capability evidence"),))
    if not allow:
        with pytest.raises(PermissionError, match="approval"):
            execute_proposal(api, task.id, features, bindings=bindings())
        assert not calls and not api.tasks.runs(task.id)
    else:
        execute_proposal(api, task.id, features, bindings=bindings(), allow_upgrade=True)
        assert (source / "artifact.txt").read_text() == "selected=super-choice"
        assert len(calls) == len(api.tasks.runs(task.id)) == 1


def test_high_complexity_does_not_hide_historical_upgrade_approval(case):
    api, _, task, _, calls = case
    features = TaskFeatures(complexity="high", history=(Failure("capacity", native_started=False, evidence="prestart failure"),))
    with pytest.raises(PermissionError):
        execute_proposal(api, task.id, features, bindings=bindings())
    assert not calls


@pytest.mark.parametrize("failure", [Failure("permission", native_started=False),
                                      Failure("capacity", native_started=True, evidence="already started"),
                                      Failure("unknown", native_started=None),
                                      Failure("capacity", native_started=False, partial_work=True, evidence="partial")])
def test_denied_started_unknown_or_partial_history_cannot_be_overridden_by_flag(case, failure):
    api, _, task, _, calls = case
    with pytest.raises((PermissionError, ValueError)):
        execute_proposal(api, task.id, TaskFeatures(history=(failure,)), bindings=bindings(), allow_upgrade=True)
    assert not calls and not api.tasks.runs(task.id)


def test_native_bypass_never_touches_gateway_discovery(case):
    api, _, task, _, calls = case
    class ForbiddenDiscovery:
        def model_profiles(self):
            pytest.fail("Native transport must not discover gateways")
    execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(), discovery=ForbiddenDiscovery(), transport="native")
    assert len(calls) == 1


def test_gateway_catalog_is_read_once_and_canonical_order_is_unchanged(case):
    api, workspace, task, _, calls = case
    class Discovery:
        count = 0
        def model_profiles(self):
            self.count += 1
            return [ModelProfile("first", "sub"), ModelProfile("second", "sub")]
    discovery = Discovery()
    execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(), discovery=discovery, transport="gateway")
    proposal = route_events(api, workspace, task)[0]["payload"]["proposal"]
    assert [match["profile_id"] for match in proposal["matches"]] == ["first", "second"]
    assert discovery.count == len(calls) == 1


def test_native_failure_preserves_artifact_and_does_not_fallback_to_other_tier(case):
    api, workspace, task, source, calls = case
    run = execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(fixture_failure=True))
    assert run.status == "failed" and (source / "artifact.txt").exists()
    assert len(calls) == len(api.tasks.runs(task.id)) == 1
    assert route_events(api, workspace, task)[-1]["payload"]["run_status"] == "failed"


def test_dispatch_exception_is_propagated_and_no_automatic_replay_is_recorded(case):
    api, workspace, task, _, calls = case
    with pytest.raises(OSError, match="synthetic unavailable"):
        execute_proposal(api, task.id, TaskFeatures(), bindings=bindings(fixture_raise=True))
    assert len(calls) == 1
    final = route_events(api, workspace, task)[-1]
    assert final["kind"] == "route.failed" and final["payload"]["automatic_replay"] is False


def test_binding_configuration_cannot_override_task_model_or_resume():
    for key in ("task_id", "runtime", "model", "session_id"):
        with pytest.raises(ValueError, match="override"):
            RuntimeBinding("claude-code", options={key:"override"})
    with pytest.raises(ValueError, match="callable"):
        ProgramBinding("not-code", "module:import_me")
