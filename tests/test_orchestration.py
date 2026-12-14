"""Recommendations consume synthetic catalogs/failure facts only, never real models."""
from dataclasses import replace
import json

import pytest

from praxismesh.orchestration import (
    Failure, ModelProfile, TaskFeatures, advise_recovery, estimate_cost,
    profiles_from_gateway_targets, propose,
)


@pytest.fixture
def catalog():
    return (
        ModelProfile("sub-a", "sub", {"coding", "tools"}, 32000,
                     {"input_per_million":1.0,"output_per_million":4.0}, "available"),
        ModelProfile("super-a", "super", {"coding", "tools", "vision"}, 200000,
                     {"input_per_million":5.0,"output_per_million":20.0}, "available"),
    )


class NoDiscovery:
    def model_profiles(self):
        raise AssertionError("Discovery must be bypassed")


def test_deterministic_avoids_both_discovery_and_llm(catalog):
    proposal = propose(TaskFeatures(deterministic=True), discovery=NoDiscovery())
    assert proposal.requirement.tier == "deterministic"
    assert proposal.matches == ()
    assert proposal.served_model is None and proposal.usage is None and proposal.cost_usd is None
    assert "no_model_discovery_or_inference_needed" in proposal.notes


def test_native_service_bypasses_gateway_without_a_catalog():
    proposal = propose(TaskFeatures(complexity="high"), transport="native", discovery=NoDiscovery())
    assert proposal.transport == "native" and proposal.requirement.tier == "super"
    assert "gateway_bypassed_native_runtime_owns_model_selection" in proposal.notes
    assert proposal.matches == ()


def test_tiers_are_separate_from_roles_runtimes_and_providers(catalog):
    local = propose(TaskFeatures(complexity="low"), profiles=catalog)
    complex_task = propose(TaskFeatures(complexity="high"), profiles=catalog)
    high_risk = propose(TaskFeatures(complexity="low", risk="high"), profiles=catalog)
    assert local.requirement.tier == "sub"
    assert complex_task.requirement.tier == high_risk.requirement.tier == "super"
    serialized = local.to_dict()
    assert not any(key in serialized for key in ("role", "runtime", "provider", "selected_account"))
    assert [match.profile_id for match in local.matches] == [profile.id for profile in catalog]
    assert "selected_target" not in serialized
    json.dumps(serialized)


def test_capability_and_context_can_suggest_super_only_from_known_catalog(catalog):
    vision = propose(TaskFeatures(required_capabilities={"vision"}), profiles=catalog)
    large = propose(TaskFeatures(context_tokens=64000), profiles=catalog)
    assert vision.requirement.tier == large.requirement.tier == "super"
    assert "only_super_explicitly_fits_supplied_catalog" in vision.requirement.reasons
    assert vision.matches[1].status == "compatible"
    unknown_sub = replace(catalog[0], capabilities=None, context_limit=None)
    unknown = propose(TaskFeatures(required_capabilities={"vision"}), profiles=(unknown_sub, catalog[1]))
    assert unknown.requirement.tier == "sub"
    assert unknown.matches[0].status == "unknown"
    assert "capabilities_unknown" in unknown.matches[0].reasons


def test_empty_catalog_does_not_claim_models_do_not_exist():
    proposal = propose(TaskFeatures(required_capabilities={"some-future-capability"}))
    assert proposal.requirement.tier == "sub"
    assert "catalog_unknown_not_a_claim_that_no_model_exists" in proposal.notes


def test_gateway_discovery_uses_one_public_snapshot_and_keeps_order(catalog):
    class Catalog:
        calls = 0
        def model_profiles(self):
            self.calls += 1
            return tuple(reversed(catalog))
    discovery = Catalog()
    proposal = propose(TaskFeatures(), discovery=discovery)
    assert discovery.calls == 1
    assert [item.profile_id for item in proposal.matches] == ["super-a", "sub-a"]


def test_budget_does_not_downgrade_required_intelligence(catalog):
    features = TaskFeatures(complexity="high", budget_usd=0.001,
                            estimated_input_tokens=10000, estimated_output_tokens=1000)
    proposal = propose(features, profiles=catalog)
    assert proposal.requirement.tier == "super"
    assert proposal.matches[1].status == "incompatible"
    assert "over_budget" in proposal.matches[1].reasons
    assert proposal.matches[1].estimated_cost_usd == pytest.approx(0.07)
    assert "budget_or_fit_not_established_no_automatic_downgrade" in proposal.notes
    assert proposal.cost_usd is None


def test_cost_estimate_requires_both_rates_and_both_token_counts(catalog):
    features = TaskFeatures(estimated_input_tokens=1_000_000, estimated_output_tokens=100000)
    assert estimate_cost(catalog[0], features) == pytest.approx(1.4)
    assert estimate_cost(catalog[0], replace(features, estimated_output_tokens=None)) is None
    partial_price = replace(catalog[0], pricing={"input_per_million":1.0})
    assert estimate_cost(partial_price, features) is None
    unknown_price = replace(catalog[0], pricing=None)
    proposal = propose(replace(features, budget_usd=1), profiles=(unknown_price,))
    assert proposal.matches[0].status == "unknown"
    assert "cost_unknown" in proposal.matches[0].reasons
    assert proposal.matches[0].estimated_cost_usd is None
    free = replace(catalog[0], pricing={"input_per_million":0,"output_per_million":0})
    assert estimate_cost(free, features) == 0
    assert propose(features, profiles=(free,)).cost_usd is None


def test_missing_availability_or_context_stays_unknown(catalog):
    unknown = replace(catalog[0], context_limit=None, availability="unknown")
    proposal = propose(TaskFeatures(context_tokens=1000), profiles=(unknown,))
    assert proposal.matches[0].status == "unknown"
    assert set(proposal.matches[0].reasons) == {"context_limit_unknown", "availability_unknown"}
    busy = propose(TaskFeatures(), profiles=(replace(catalog[0], availability="busy"),))
    assert busy.matches[0].status == "unavailable"
    assert busy.matches[0].reasons == ("busy",)


def test_capacity_history_changes_proposal_but_does_not_execute(catalog):
    failure = Failure("capacity", native_started=False, evidence="Public interface explicitly rejects unsupported context windows")
    proposal = propose(TaskFeatures(history=(failure,)), profiles=catalog)
    assert proposal.requirement.tier == "super"
    assert "documented_prestart_capacity_failure" in proposal.requirement.reasons
    advice = advise_recovery("sub", failure)
    assert advice.action == "suggest_upgrade" and advice.suggested_tier == "super"
    assert advice.requires_approval and not advice.can_replay


@pytest.mark.parametrize("kind", ["environment", "timeout", "permission", "rate_limit", "task_unclear", "unknown"])
def test_noncapacity_failure_never_upgrades_or_replays(catalog, kind):
    failure = Failure(kind, native_started=False, evidence="Original error saved")
    advice = advise_recovery("sub", failure)
    proposal = propose(TaskFeatures(history=(failure,)), profiles=catalog)
    assert advice.suggested_tier is None and not advice.can_replay
    assert proposal.requirement.tier == "sub"
    if kind == "permission":
        assert advice.action == "stop_permission" and advice.requires_approval
    if kind == "environment":
        assert advice.action == "repair_environment" and not advice.requires_approval


@pytest.mark.parametrize("started,partial", [(True,False),(None,False),(False,True)])
def test_started_unknown_or_partial_never_suggests_cross_model_replay(started, partial):
    failure = Failure("capacity", native_started=started, partial_work=partial, evidence="A failure")
    advice = advise_recovery("sub", failure)
    assert advice.action == "inspect_existing_execution"
    assert advice.suggested_tier is None and not advice.can_replay
    assert not advice.requires_approval
    assert propose(TaskFeatures(history=(failure,))).requirement.tier == "sub"


def test_stale_capacity_history_does_not_override_latest_environment_failure():
    history = (Failure("capacity", False, "capability insufficiency"), Failure("environment", False, "Dependency missing"))
    assert propose(TaskFeatures(history=history)).requirement.tier == "sub"
    no_evidence = Failure("capacity", False)
    assert propose(TaskFeatures(history=(no_evidence,))).requirement.tier == "sub"
    assert advise_recovery("sub", no_evidence).action == "need_capacity_evidence"
    assert advise_recovery("super", history[0]).suggested_tier is None


def test_public_gateway_projection_never_infers_tiers_or_actual_execution():
    targets = [
        {"id":"first", "agent":"some-cli", "model":"requested-model", "alias":"super-sounding-alias",
         "provider":"provider-a", "account":{"mode":"auto"}, "capabilities":["native_tools"]},
        {"id":"second", "capabilities":["native_tools"]},
    ]
    with pytest.raises(ValueError, match="lacks explicit tier"):
        profiles_from_gateway_targets(targets, tiers={})
    profiles = profiles_from_gateway_targets(targets, tiers={"first":"sub","second":"super"})
    assert [profile.id for profile in profiles] == ["first", "second"]
    assert profiles[0].availability == "unknown" and profiles[0].pricing is None
    assert profiles[0].context_limit is None
    assert profiles[0].capabilities == frozenset({"native_tools"})
    assert "requested-model" not in json.dumps(profiles[0].to_dict())
    proposal = propose(TaskFeatures(), profiles=profiles).to_dict()
    assert proposal["served_model"] is None and proposal["usage"] is None and proposal["cost_usd"] is None


def test_explicit_gateway_profile_metadata_is_consumed_without_reordering():
    profiles = profiles_from_gateway_targets([{"id":"b"},{"id":"a"}], tiers={"a":"super","b":"sub"},
        metadata={"b":{"availability":"available","context_limit":1234,"capabilities":["coding"],
                       "pricing":{"input_per_million":1,"output_per_million":2}}})
    assert [profile.id for profile in profiles] == ["b", "a"]
    assert profiles[0].context_limit == 1234 and profiles[0].availability == "available"
    assert profiles[1].capabilities is None
    assert json.loads(json.dumps(profiles[0].to_dict()))["pricing"]["output_per_million"] == 2


@pytest.mark.parametrize("change", [
    {"complexity":"magic"}, {"risk":"critical"}, {"deterministic":"yes"},
    {"context_tokens":-1}, {"context_tokens":1.5}, {"budget_usd":float("nan")},
    {"budget_usd":float("inf")}, {"budget_usd":-1}, {"budget_usd":True},
    {"estimated_input_tokens":-1}, {"required_capabilities":"coding"},
    {"required_capabilities":None}, {"history":("timeout",)},
])
def test_invalid_features_are_actionable(change):
    with pytest.raises(ValueError):
        TaskFeatures(**change)


@pytest.mark.parametrize("change", [
    {"id":""}, {"tier":"architect"}, {"tier":"deterministic"}, {"availability":"green"},
    {"pricing":{"input_per_million":-1}}, {"pricing":{"input_per_million":float("nan")}},
    {"context_limit":1.5}, {"capabilities":"tools"},
])
def test_invalid_profile_metadata_is_not_guessed(change):
    values = {"id":"a","tier":"sub", **change}
    with pytest.raises(ValueError):
        ModelProfile(**values)


def test_invalid_and_duplicate_catalogs_do_not_create_hidden_priorities(catalog):
    with pytest.raises(ValueError, match="catalog sources"):
        propose(TaskFeatures(), profiles=catalog, discovery=NoDiscovery())
    with pytest.raises(ValueError, match="Duplicate"):
        propose(TaskFeatures(), profiles=(catalog[0], catalog[0]))
    with pytest.raises(ValueError, match="transport"):
        propose(TaskFeatures(), transport="secret-auto")
    with pytest.raises(ValueError, match="ModelProfile"):
        propose(TaskFeatures(), profiles=({"id":"untyped"},))
    with pytest.raises(ValueError):
        Failure("not-a-failure-kind")
    with pytest.raises(ValueError):
        Failure("capacity", native_started="unknown")
