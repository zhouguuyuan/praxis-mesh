"""Describe model requirements and dispatch once through Platform; gateway/Runtime retain Provider/account/retry ownership."""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Callable, Literal, Mapping, Protocol, Sequence

Tier = Literal["deterministic", "sub", "super"]
Availability = Literal["available", "unavailable", "busy", "unknown"]
FailureKind = Literal["capacity", "environment", "timeout", "permission", "rate_limit", "task_unclear", "unknown"]


def _text(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a nonempty string")
    return value.strip()


def _nonnegative(value, field_name):
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or value < 0
    ):
        raise ValueError(f"{field_name} must be finite and nonnegative or None")


def _tokens(value, field_name):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError(f"{field_name} must be a nonnegative integer or None")


def _capabilities(values):
    if values is None:
        return None
    if isinstance(values, str):
        raise ValueError("capabilities must be a collection of strings, not a single string")
    return frozenset(_text(value, "capability") for value in values)


@dataclass(frozen=True)
class ModelProfile:
    id: str
    tier: Literal["sub", "super"]
    capabilities: frozenset[str] | None = None
    context_limit: int | None = None
    pricing: Mapping[str, float | None] | None = None
    availability: Availability = "unknown"

    def __post_init__(self):
        object.__setattr__(self, "id", _text(self.id, "id"))
        if self.tier not in {"sub", "super"}:
            raise ValueError("Model tier must explicitly be sub or super, never inferred from name/Role")
        object.__setattr__(self, "capabilities", _capabilities(self.capabilities))
        _tokens(self.context_limit, "context_limit")
        if self.availability not in {"available", "unavailable", "busy", "unknown"}:
            raise ValueError("Unknown availability")
        if self.pricing is not None:
            if not isinstance(self.pricing, Mapping):
                raise ValueError("pricing must be a public numeric mapping or None")
            pricing = dict(self.pricing)
            for key, value in pricing.items():
                _text(key, "pricing key")
                _nonnegative(value, "pricing value")
            object.__setattr__(self, "pricing", pricing)

    def to_dict(self):
        return {
            "id": self.id, "tier": self.tier,
            "capabilities": sorted(self.capabilities) if self.capabilities is not None else None,
            "context_limit": self.context_limit,
            "pricing": dict(self.pricing) if self.pricing is not None else None,
            "availability": self.availability,
        }


class GatewayDiscovery(Protocol):
    """External adapters supply public catalogs; Core imports no gateway or authentication configuration."""
    def model_profiles(self) -> Sequence[ModelProfile]: ...


@dataclass(frozen=True)
class Failure:
    kind: FailureKind
    native_started: bool | None = None
    evidence: str | None = None
    partial_work: bool = False

    def __post_init__(self):
        if self.kind not in {"capacity", "environment", "timeout", "permission", "rate_limit", "task_unclear", "unknown"}:
            raise ValueError("Unknown failure kind; arbitrary error text cannot establish model capability insufficiency")
        if self.native_started is not None and type(self.native_started) is not bool:
            raise ValueError("native_started must be bool or None")
        if type(self.partial_work) is not bool:
            raise ValueError("partial_work must be bool")
        if self.evidence is not None:
            _text(self.evidence, "failure evidence")


@dataclass(frozen=True)
class TaskFeatures:
    complexity: Literal["low", "medium", "high"] = "medium"
    risk: Literal["low", "medium", "high"] = "low"
    deterministic: bool = False
    required_capabilities: frozenset[str] = frozenset()
    context_tokens: int | None = None
    budget_usd: float | None = None
    estimated_input_tokens: int | None = None
    estimated_output_tokens: int | None = None
    history: tuple[Failure, ...] = ()

    def __post_init__(self):
        if self.complexity not in {"low", "medium", "high"} or self.risk not in {"low", "medium", "high"}:
            raise ValueError("complexity/risk must be low, medium or high")
        if type(self.deterministic) is not bool:
            raise ValueError("deterministic must be an explicit bool")
        caps = _capabilities(self.required_capabilities)
        if caps is None:
            raise ValueError("required_capabilities must be an explicit collection, possibly empty")
        object.__setattr__(self, "required_capabilities", caps)
        _tokens(self.context_tokens, "context_tokens")
        _tokens(self.estimated_input_tokens, "estimated_input_tokens")
        _tokens(self.estimated_output_tokens, "estimated_output_tokens")
        _nonnegative(self.budget_usd, "budget_usd")
        history = tuple(self.history)
        if any(not isinstance(item, Failure) for item in history):
            raise ValueError("history must contain structured Failure records")
        object.__setattr__(self, "history", history)


@dataclass(frozen=True)
class ModelRequirement:
    tier: Tier
    capabilities: frozenset[str]
    context_tokens: int | None
    budget_usd: float | None
    reasons: tuple[str, ...]

    def to_dict(self):
        return {"tier": self.tier, "capabilities": sorted(self.capabilities),
                "context_tokens": self.context_tokens, "budget_usd": self.budget_usd,
                "reasons": list(self.reasons)}


@dataclass(frozen=True)
class ProfileMatch:
    profile_id: str
    status: Literal["compatible", "incompatible", "unavailable", "unknown"]
    reasons: tuple[str, ...]
    estimated_cost_usd: float | None = None

    def to_dict(self):
        return {"profile_id": self.profile_id, "status": self.status,
                "reasons": list(self.reasons), "estimated_cost_usd": self.estimated_cost_usd}


@dataclass(frozen=True)
class RouteProposal:
    requirement: ModelRequirement
    transport: Literal["gateway", "native"]
    matches: tuple[ProfileMatch, ...]
    notes: tuple[str, ...] = ()
    # Catalogs, requested tiers and candidates are not execution evidence and cannot imply the following fields.
    served_model: None = field(default=None, init=False)
    usage: None = field(default=None, init=False)
    cost_usd: None = field(default=None, init=False)

    def to_dict(self):
        return {"requirement": self.requirement.to_dict(), "transport": self.transport,
                "matches": [item.to_dict() for item in self.matches], "notes": list(self.notes),
                "served_model": self.served_model, "usage": self.usage, "cost_usd": self.cost_usd}


def estimate_cost(profile: ModelProfile, features: TaskFeatures) -> float | None:
    """Estimate explicit uncached tokens only; missing prices/tokens never become zero."""
    if profile.pricing is None:
        return None
    input_rate = profile.pricing.get("input_per_million")
    output_rate = profile.pricing.get("output_per_million")
    if any(value is None for value in (input_rate, output_rate,
                                      features.estimated_input_tokens, features.estimated_output_tokens)):
        return None
    result = (input_rate * features.estimated_input_tokens
              + output_rate * features.estimated_output_tokens) / 1_000_000
    return result if math.isfinite(result) else None


def _technical_fit(profile: ModelProfile, features: TaskFeatures) -> bool | None:
    unknown = False
    if features.required_capabilities:
        if profile.capabilities is None:
            unknown = True
        elif not features.required_capabilities <= profile.capabilities:
            return False
    if features.context_tokens is not None:
        if profile.context_limit is None:
            unknown = True
        elif profile.context_limit < features.context_tokens:
            return False
    return None if unknown else True


def match_profile(profile: ModelProfile, requirement: ModelRequirement,
                  features: TaskFeatures) -> ProfileMatch:
    reasons = []
    unknown = False
    estimate = estimate_cost(profile, features)
    if profile.tier != requirement.tier:
        reasons.append("tier_mismatch")
    if requirement.capabilities:
        if profile.capabilities is None:
            reasons.append("capabilities_unknown")
            unknown = True
        elif not requirement.capabilities <= profile.capabilities:
            reasons.append("missing_capabilities")
    if requirement.context_tokens is not None:
        if profile.context_limit is None:
            reasons.append("context_limit_unknown")
            unknown = True
        elif profile.context_limit < requirement.context_tokens:
            reasons.append("context_limit_insufficient")
    if requirement.budget_usd is not None:
        if estimate is None:
            reasons.append("cost_unknown")
            unknown = True
        elif estimate > requirement.budget_usd:
            reasons.append("over_budget")
    incompatible = {"tier_mismatch", "missing_capabilities", "context_limit_insufficient", "over_budget"}
    if incompatible.intersection(reasons):
        status = "incompatible"
    elif profile.availability in {"busy", "unavailable"}:
        reasons.append(profile.availability)
        status = "unavailable"
    else:
        if profile.availability == "unknown":
            reasons.append("availability_unknown")
            unknown = True
        status = "unknown" if unknown else "compatible"
    return ProfileMatch(profile.id, status, tuple(reasons), estimate)


def propose(features: TaskFeatures, *, profiles: Sequence[ModelProfile] = (),
            discovery: GatewayDiscovery | None = None, transport="gateway") -> RouteProposal:
    """Pure recommendations without startup/retry/downgrade/account selection/config edits; retain caller catalog order."""
    if transport not in {"gateway", "native"}:
        raise ValueError("transport must be gateway or native")
    if profiles and discovery is not None:
        raise ValueError("profiles and discovery are mutually exclusive catalog sources")
    if features.deterministic:
        return RouteProposal(ModelRequirement(
            "deterministic", features.required_capabilities, features.context_tokens,
            features.budget_usd, ("explicit_deterministic_operation",),
        ), transport, (), ("no_model_discovery_or_inference_needed",))
    # Native mode performs no gateway discovery and remains usable without a gateway.
    if discovery is not None and transport == "gateway":
        profiles = tuple(discovery.model_profiles())
    profiles = tuple(profiles)
    if any(not isinstance(profile, ModelProfile) for profile in profiles):
        raise ValueError("Catalog must return ModelProfile objects")
    if len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Duplicate model catalog IDs cannot create an implicit priority system")
    tier: Tier = "sub"
    reasons = ["bounded_local_cognition"]
    if features.complexity == "high":
        tier = "super"
        reasons.append("high_complexity")
    if features.risk == "high":
        tier = "super"
        reasons.append("high_risk")
    eligible_history = [item for item in features.history[-1:] if (
        item.kind == "capacity" and item.native_started is False
        and not item.partial_work and item.evidence is not None
    )]
    if tier == "sub" and eligible_history:
        tier = "super"
        reasons.append("documented_prestart_capacity_failure")
    if tier == "sub" and (features.required_capabilities or features.context_tokens is not None):
        sub = [profile for profile in profiles if profile.tier == "sub" and profile.availability == "available"]
        strong = [profile for profile in profiles if profile.tier == "super" and profile.availability == "available"]
        # Missing metadata does not mean insufficient capability; suggest upgrades only for explicit compatible public entries.
        if (not any(_technical_fit(profile, features) is not False for profile in sub)
                and any(_technical_fit(profile, features) is True for profile in strong)):
            tier = "super"
            reasons.append("only_super_explicitly_fits_supplied_catalog")
    requirement = ModelRequirement(tier, features.required_capabilities, features.context_tokens,
                                   features.budget_usd, tuple(reasons))
    matches = tuple(match_profile(profile, requirement, features) for profile in profiles)
    notes = ["proposal_only_no_execution_or_replay"]
    if not profiles:
        notes.append("catalog_unknown_not_a_claim_that_no_model_exists")
    if transport == "native":
        notes.append("gateway_bypassed_native_runtime_owns_model_selection")
    if features.budget_usd is not None:
        if not any(item.status == "compatible" for item in matches):
            notes.append("budget_or_fit_not_established_no_automatic_downgrade")
    return RouteProposal(requirement, transport, matches, tuple(notes))


@dataclass(frozen=True)
class RecoveryAdvice:
    action: str
    reason: str
    suggested_tier: Tier | None = None
    can_replay: bool = field(default=False, init=False)
    requires_approval: bool = True

    def to_dict(self):
        return {"action": self.action, "reason": self.reason,
                "suggested_tier": self.suggested_tier, "can_replay": self.can_replay,
                "requires_approval": self.requires_approval}


def advise_recovery(current_tier: Tier, failure: Failure) -> RecoveryAdvice:
    if current_tier not in {"deterministic", "sub", "super"}:
        raise ValueError("Unknown current_tier")
    if failure.kind == "permission":
        return RecoveryAdvice("stop_permission", "Actual permission denial; no model/account/channel switching to bypass it")
    if failure.native_started is not False or failure.partial_work:
        return RecoveryAdvice("inspect_existing_execution", "Started, unknown startup or partial work; recover facts before any replay", requires_approval=False)
    if failure.kind == "capacity":
        if not failure.evidence:
            return RecoveryAdvice("need_capacity_evidence", "Unverified capability labels cannot justify upgrades", requires_approval=False)
        if current_tier == "sub":
            return RecoveryAdvice("suggest_upgrade", "Confirmed not-started capability insufficiency; upgrades still require budget and authorization", "super")
        return RecoveryAdvice("inspect_capacity", "No automatic successor for this tier; no new pool or paid fallback", requires_approval=False)
    actions = {
        "environment": ("repair_environment", "Dependency/environment failure does not establish model insufficiency"),
        "timeout": ("inspect_timeout", "Timeout does not prove model insufficiency or authorize automatic replay"),
        "rate_limit": ("defer_to_gateway", "The existing canonical pool owns availability and prelaunch routing"),
        "task_unclear": ("request_input", "Goal/acceptance information is insufficient; necessary clarification required"),
        "unknown": ("inspect_failure", "Unknown failure kind; do not infer capability insufficiency"),
    }
    action, reason = actions[failure.kind]
    return RecoveryAdvice(action, reason, requires_approval=failure.kind == "task_unclear")


def profiles_from_gateway_targets(targets: Sequence[Mapping], *, tiers: Mapping[str, str],
                                  metadata: Mapping[str, Mapping] | None = None) -> tuple[ModelProfile, ...]:
    """Consume public ExecutionTarget.to_dict snapshots; real producers must explicitly supply tiers/prices."""
    metadata = metadata or {}
    profiles = []
    for target in targets:
        key = _text(target.get("id"), "target id")
        if key not in tiers:
            raise ValueError(f"Target {key} lacks explicit tier; never infer it from alias, model or agent name")
        extra = metadata.get(key, {})
        profiles.append(ModelProfile(
            key, tiers[key],
            extra.get("capabilities", target.get("capabilities")),
            extra.get("context_limit"), extra.get("pricing"), extra.get("availability", "unknown"),
        ))
    if len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("Duplicate public target ID")
    return tuple(profiles)


@dataclass(frozen=True)
class RuntimeBinding:
    """Explicit trusted host execution binding, not another platform model pool/provider selector."""
    runtime: str
    model: str | None = None
    profile_id: str | None = None
    options: Mapping[str, object] = field(default_factory=dict)

    def __post_init__(self):
        object.__setattr__(self, "runtime", _text(self.runtime, "runtime"))
        if self.model is not None:
            object.__setattr__(self, "model", _text(self.model, "model"))
        if self.profile_id is not None:
            object.__setattr__(self, "profile_id", _text(self.profile_id, "profile_id"))
        if not isinstance(self.options, Mapping) or any(not isinstance(key, str) for key in self.options):
            raise ValueError("options must be a trusted host Runtime-parameter mapping")
        if set(self.options) & {"task_id", "runtime", "model", "session_id"}:
            raise ValueError("options cannot override Task/runtime/model or implicitly resume; use explicit native recovery")
        object.__setattr__(self, "options", dict(self.options))


@dataclass(frozen=True)
class ProgramBinding:
    """Use existing Platform.program for deterministic work; never import callables from configuration/model output."""
    operation: str
    callback: Callable[[], dict]

    def __post_init__(self):
        object.__setattr__(self, "operation", _text(self.operation, "operation"))
        if not callable(self.callback):
            raise ValueError("Deterministic operations require a trusted host callable")


def execute_proposal(platform, task_id: str, features: TaskFeatures, *,
                     bindings: Mapping[Tier, RuntimeBinding | ProgramBinding],
                     profiles: Sequence[ModelProfile] = (), discovery: GatewayDiscovery | None = None,
                     transport="native", allow_upgrade=False):
    """One explicitly authorized dispatch without a retry loop between capability reasoning and account selection.

    allow_upgrade carries existing host approval only, never new spending, permissions or production authority.
    budget checks explicit price/token estimates, not provider billing hard limits.
    """
    import uuid

    if not isinstance(features, TaskFeatures):
        raise ValueError("features must be TaskFeatures")
    if type(allow_upgrade) is not bool:
        raise ValueError("allow_upgrade must be an explicit bool; Roles/strings cannot imply authorization")
    if not isinstance(bindings, Mapping) or set(bindings) - {"deterministic", "sub", "super"}:
        raise ValueError("bindings accept only explicit deterministic/sub/super bindings")
    task = platform.tasks.get(task_id)
    route_id = uuid.uuid4().hex
    dispatched = False

    def emit(kind, payload, run_id=None):
        with platform.store.transaction() as db:
            platform.store.emit(db, kind, workspace_id=task.workspace_id, task_id=task_id,
                                run_id=run_id, payload={"route_id": route_id, **payload})

    try:
        if profiles and discovery is not None:
            raise ValueError("profiles and discovery are mutually exclusive catalog sources")
        # Like propose, ordinary programs/native paths perform no gateway discovery.
        catalog = () if features.deterministic else tuple(profiles)
        if not features.deterministic and discovery is not None and transport == "gateway":
            catalog = tuple(discovery.model_profiles())
        proposal = propose(features, profiles=catalog, transport=transport)
        tier = proposal.requirement.tier
        emit("route.proposed", {"proposal": proposal.to_dict()})
        if any(item.kind == "permission" for item in features.history):
            raise PermissionError("Native permission denial exists; routing cannot replay through another model/account/channel")
        if any(item.native_started is not False or item.partial_work for item in features.history):
            raise ValueError("Historical execution started, has unknown startup or partial work; inspect the original Run before replay")
        capacity_upgrade = tier == "super" and any(
            item.kind == "capacity" and item.native_started is False and not item.partial_work
            and item.evidence is not None for item in features.history[-1:]
        )
        if capacity_upgrade and not allow_upgrade:
            raise PermissionError("Model upgrade recommended; real existing host approval required, without automatic spending increase")
        binding = bindings.get(tier)
        if tier == "deterministic":
            if not isinstance(binding, ProgramBinding):
                raise NotImplementedError("Deterministic requirements lack ProgramBinding; no model substitution")
            dispatched = True
            run = platform.program(task_id, binding.operation, binding.callback)
        else:
            if not isinstance(binding, RuntimeBinding):
                raise NotImplementedError(f"{tier} Requirements lack explicit RuntimeBinding; no silent downgrade/pool switch")
            match = None
            if binding.profile_id is not None:
                match = next((item for item in proposal.matches if item.profile_id == binding.profile_id), None)
                if match is None:
                    raise ValueError("Bound profile_id has no public metadata; model names cannot fabricate it")
                if match.status in {"incompatible", "unavailable"}:
                    raise ValueError("Bound model violates capability/window/budget constraints or is explicitly unavailable:" + ",".join(match.reasons))
            if features.budget_usd is not None:
                if match is None or match.estimated_cost_usd is None:
                    raise ValueError("Budget estimate unknown; explicit profile/prices/input-output tokens required, never assume free")
                if match.estimated_cost_usd > features.budget_usd:
                    raise ValueError("Required capability estimate exceeds budget; no silent downgrade or execution")
            # options may contain private connectivity details; never broadcast them in events.
            emit("route.selected", {"tier": tier, "runtime": binding.runtime,
                                    "requested_model": binding.model, "profile_id": binding.profile_id,
                                    "fit_status": match.status if match else "unknown",
                                    "estimated_cost_usd": match.estimated_cost_usd if match else None})
            dispatched = True
            run = platform.run(task_id, binding.runtime, model=binding.model, **binding.options)
        persisted = platform.tasks.get_run(run.id)
        if persisted.task_id != task_id:
            raise ValueError("Execution entry returned no actual Run for the selected Task; dispatch is not successful")
        emit("route.dispatched", {"tier": tier, "run_status": persisted.status,
                                  "automatic_replay": False}, run_id=persisted.id)
        return persisted
    except BaseException as exc:
        emit("route.failed" if dispatched else "route.rejected", {
            "error_type": type(exc).__name__, "automatic_replay": False,
        })
        raise
