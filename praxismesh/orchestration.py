"""提出模型能力需求并向既有 Platform 一次派工；Provider、账号和重试仍归网关／Runtime。"""
from __future__ import annotations

from dataclasses import dataclass, field
import math
from typing import Callable, Literal, Mapping, Protocol, Sequence

Tier = Literal["deterministic", "sub", "super"]
Availability = Literal["available", "unavailable", "busy", "unknown"]
FailureKind = Literal["capacity", "environment", "timeout", "permission", "rate_limit", "task_unclear", "unknown"]


def _text(value, field_name):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} 必须是非空字符串")
    return value.strip()


def _nonnegative(value, field_name):
    if value is not None and (
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(value) or value < 0
    ):
        raise ValueError(f"{field_name} 必须是有限非负数或 None")


def _tokens(value, field_name):
    if value is not None and (type(value) is not int or value < 0):
        raise ValueError(f"{field_name} 必须是非负整数或 None")


def _capabilities(values):
    if values is None:
        return None
    if isinstance(values, str):
        raise ValueError("capabilities 必须是字符串集合，而非单个字符串")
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
            raise ValueError("模型 tier 必须显式为 sub 或 super，不能从名称或角色推断")
        object.__setattr__(self, "capabilities", _capabilities(self.capabilities))
        _tokens(self.context_limit, "context_limit")
        if self.availability not in {"available", "unavailable", "busy", "unknown"}:
            raise ValueError("未知 availability")
        if self.pricing is not None:
            if not isinstance(self.pricing, Mapping):
                raise ValueError("pricing 必须是公开数值映射或 None")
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
    """由外部适配器提供公开目录；核心不导入 gateway 或读取认证配置。"""
    def model_profiles(self) -> Sequence[ModelProfile]: ...


@dataclass(frozen=True)
class Failure:
    kind: FailureKind
    native_started: bool | None = None
    evidence: str | None = None
    partial_work: bool = False

    def __post_init__(self):
        if self.kind not in {"capacity", "environment", "timeout", "permission", "rate_limit", "task_unclear", "unknown"}:
            raise ValueError("未知故障类型；不能凭任意错误文本推断模型能力不足")
        if self.native_started is not None and type(self.native_started) is not bool:
            raise ValueError("native_started 必须为 bool 或 None")
        if type(self.partial_work) is not bool:
            raise ValueError("partial_work 必须为 bool")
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
            raise ValueError("complexity/risk 必须是 low、medium 或 high")
        if type(self.deterministic) is not bool:
            raise ValueError("deterministic 必须是明确的 bool")
        caps = _capabilities(self.required_capabilities)
        if caps is None:
            raise ValueError("required_capabilities 必须是明确集合，可以为空")
        object.__setattr__(self, "required_capabilities", caps)
        _tokens(self.context_tokens, "context_tokens")
        _tokens(self.estimated_input_tokens, "estimated_input_tokens")
        _tokens(self.estimated_output_tokens, "estimated_output_tokens")
        _nonnegative(self.budget_usd, "budget_usd")
        history = tuple(self.history)
        if any(not isinstance(item, Failure) for item in history):
            raise ValueError("history 必须由结构化 Failure 组成")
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
    # 目录、请求等级及候选不是执行证据，不能推导以下字段。
    served_model: None = field(default=None, init=False)
    usage: None = field(default=None, init=False)
    cost_usd: None = field(default=None, init=False)

    def to_dict(self):
        return {"requirement": self.requirement.to_dict(), "transport": self.transport,
                "matches": [item.to_dict() for item in self.matches], "notes": list(self.notes),
                "served_model": self.served_model, "usage": self.usage, "cost_usd": self.cost_usd}


def estimate_cost(profile: ModelProfile, features: TaskFeatures) -> float | None:
    """仅算明确给出的未缓存 token 估算；未知价格／token 不补零。"""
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


def _technical_gaps(profile: ModelProfile, capabilities, context_tokens) -> list[str]:
    """派工策略和目录匹配共用同一能力判定；缺元数据不是已证实的不匹配。"""
    gaps = []
    if capabilities:
        if profile.capabilities is None:
            gaps.append('capabilities_unknown')
        elif not capabilities <= profile.capabilities:
            gaps.append('missing_capabilities')
    if context_tokens is not None:
        if profile.context_limit is None:
            gaps.append('context_limit_unknown')
        elif profile.context_limit < context_tokens:
            gaps.append('context_limit_insufficient')
    return gaps


_TECHNICAL_MISMATCH = {'missing_capabilities', 'context_limit_insufficient'}


def match_profile(profile: ModelProfile, requirement: ModelRequirement,
                  features: TaskFeatures) -> ProfileMatch:
    reasons = []
    estimate = estimate_cost(profile, features)
    if profile.tier != requirement.tier:
        reasons.append("tier_mismatch")
    gaps = _technical_gaps(profile, requirement.capabilities, requirement.context_tokens)
    reasons.extend(gaps)
    unknown = bool(gaps)
    if requirement.budget_usd is not None:
        if estimate is None:
            reasons.append("cost_unknown")
            unknown = True
        elif estimate > requirement.budget_usd:
            reasons.append("over_budget")
    incompatible = _TECHNICAL_MISMATCH | {"tier_mismatch", "over_budget"}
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


def _default_requirement(features: TaskFeatures, profiles: Sequence[ModelProfile]) -> ModelRequirement:
    """默认 sub/super 策略只产生需求，不持有派工、发现或重试权限。"""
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
        # 缺少元数据不等于能力不足；只在当前公开目录有明确适配项时建议较高等级。
        def gaps(profile):
            return _technical_gaps(profile, features.required_capabilities, features.context_tokens)

        if (all(_TECHNICAL_MISMATCH.intersection(gaps(profile)) for profile in sub)
                and any(not gaps(profile) for profile in strong)):
            tier = "super"
            reasons.append("only_super_explicitly_fits_supplied_catalog")
    return ModelRequirement(tier, features.required_capabilities, features.context_tokens,
                                   features.budget_usd, tuple(reasons))


def propose(features: TaskFeatures, *, profiles: Sequence[ModelProfile] = (),
            discovery: GatewayDiscovery | None = None, transport: Literal["native", "gateway"] = "gateway") -> RouteProposal:
    """纯建议，不启动、重试、降级、选号或改配置；候选顺序保持调用方目录顺序。"""
    if transport not in {"gateway", "native"}:
        raise ValueError("transport 只能是 gateway 或 native")
    if profiles and discovery is not None:
        raise ValueError("profiles 与 discovery 只能选择一个目录来源")
    if features.deterministic:
        return RouteProposal(ModelRequirement(
            "deterministic", features.required_capabilities, features.context_tokens,
            features.budget_usd, ("explicit_deterministic_operation",),
        ), transport, (), ("no_model_discovery_or_inference_needed",))
    # native 模式不触发网关发现；没有网关不妨碍原生 Agent 使用。
    if discovery is not None and transport == "gateway":
        profiles = tuple(discovery.model_profiles())
    profiles = tuple(profiles)
    if any(not isinstance(profile, ModelProfile) for profile in profiles):
        raise ValueError("目录必须返回 ModelProfile")
    if len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("模型目录 id 重复；不能合并为另一套隐式优先级")
    requirement = _default_requirement(features, profiles)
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
        raise ValueError("未知 current_tier")
    if failure.kind == "permission":
        return RecoveryAdvice("stop_permission", "真实权限拒绝；不能换模型、账号或通道绕过")
    if failure.native_started is not False or failure.partial_work:
        return RecoveryAdvice("inspect_existing_execution", "已启动、启动状态未知或有局部产物；先恢复事实，不自动重放", requires_approval=False)
    if failure.kind == "capacity":
        if not failure.evidence:
            return RecoveryAdvice("need_capacity_evidence", "不能把未证实的能力标签当作升级依据", requires_approval=False)
        if current_tier == "sub":
            return RecoveryAdvice("suggest_upgrade", "已有未启动的能力不足依据；升级仍需遵守预算与授权", "super")
        return RecoveryAdvice("inspect_capacity", "当前等级无自动后继，不新增模型池或付费回退", requires_approval=False)
    actions = {
        "environment": ("repair_environment", "依赖或执行环境故障不是模型能力不足"),
        "timeout": ("inspect_timeout", "超时不证明模型能力不足，不自动重放"),
        "rate_limit": ("defer_to_gateway", "可用性与启动前选路归既有 canonical 池所有"),
        "task_unclear": ("request_input", "目标或验收信息不足，需要必要补充"),
        "unknown": ("inspect_failure", "故障类型未知，不推断能力不足"),
    }
    action, reason = actions[failure.kind]
    return RecoveryAdvice(action, reason, requires_approval=failure.kind == "task_unclear")


def profiles_from_gateway_targets(targets: Sequence[Mapping], *, tiers: Mapping[str, str],
                                  metadata: Mapping[str, Mapping] | None = None) -> tuple[ModelProfile, ...]:
    """消费 ExecutionTarget.to_dict 的公开快照；等级与价格必须由真正生产者显式提供。"""
    metadata = metadata or {}
    profiles = []
    for target in targets:
        key = _text(target.get("id"), "target id")
        if key not in tiers:
            raise ValueError(f"目标 {key} 缺少明确 tier；不能从 alias、model 或 agent 名称推断")
        extra = metadata.get(key, {})
        profiles.append(ModelProfile(
            key, tiers[key],
            extra.get("capabilities", target.get("capabilities")),
            extra.get("context_limit"), extra.get("pricing"), extra.get("availability", "unknown"),
        ))
    if len({profile.id for profile in profiles}) != len(profiles):
        raise ValueError("公开目标 id 重复")
    return tuple(profiles)


@dataclass(frozen=True)
class RuntimeBinding:
    """可信宿主的显式执行目标，不是平台新建的模型池或 provider 选择器。"""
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
            raise ValueError("options 必须是可信宿主的 Runtime 参数映射")
        if set(self.options) & {"task_id", "runtime", "model", "session_id"}:
            raise ValueError("options 不能覆盖 Task/runtime/model 或隐式恢复会话；恢复使用原生明确入口")
        object.__setattr__(self, "options", dict(self.options))


@dataclass(frozen=True)
class ProgramBinding:
    """确定性工作使用现有 Platform.program；不从配置或模型输出导入 callable。"""
    operation: str
    callback: Callable[[], dict]

    def __post_init__(self):
        object.__setattr__(self, "operation", _text(self.operation, "operation"))
        if not callable(self.callback):
            raise ValueError("确定性操作需要可信宿主的 callable")


def execute_proposal(platform, task_id: str, features: TaskFeatures, *,
                     bindings: Mapping[Tier, RuntimeBinding | ProgramBinding],
                     profiles: Sequence[ModelProfile] = (), discovery: GatewayDiscovery | None = None,
                     transport="native", allow_upgrade=False):
    """一次明确获授权的派工；能力推断与账号选择之间不加入重试循环。

    allow_upgrade 仅承接宿主已有的升级批准，不授予新费用、权限或生产操作权。
    budget 检查的是明确价格与 token 的估算，不是供应商账单硬上限。
    """
    import uuid

    if not isinstance(features, TaskFeatures):
        raise ValueError("features 必须是 TaskFeatures")
    if type(allow_upgrade) is not bool:
        raise ValueError("allow_upgrade 必须是明确 bool，不能从角色或字符串推断授权")
    if not isinstance(bindings, Mapping) or set(bindings) - {"deterministic", "sub", "super"}:
        raise ValueError("bindings 仅接受 deterministic/sub/super 的显式绑定")
    task = platform.tasks.get(task_id)
    route_id = uuid.uuid4().hex
    dispatched = False

    def emit(kind, payload, run_id=None):
        with platform.store.transaction() as db:
            platform.store.emit(db, kind, workspace_id=task.workspace_id, task_id=task_id,
                                run_id=run_id, payload={"route_id": route_id, **payload})

    try:
        if profiles and discovery is not None:
            raise ValueError("profiles 与 discovery 只能选择一个目录来源")
        # 与 propose 一样，普通程序和 native 路径不触发网关目录探测。
        catalog = () if features.deterministic else tuple(profiles)
        if not features.deterministic and discovery is not None and transport == "gateway":
            catalog = tuple(discovery.model_profiles())
        proposal = propose(features, profiles=catalog, transport=transport)
        tier = proposal.requirement.tier
        emit("route.proposed", {"proposal": proposal.to_dict()})
        if any(item.kind == "permission" for item in features.history):
            raise PermissionError("存在原生权限拒绝，不能通过选路换模型、账号或通道重放")
        if any(item.native_started is not False or item.partial_work for item in features.history):
            raise ValueError("历史执行已启动、启动未知或有局部成果；先核实原运行，不自动重放")
        capacity_upgrade = tier == "super" and any(
            item.kind == "capacity" and item.native_started is False and not item.partial_work
            and item.evidence is not None for item in features.history[-1:]
        )
        if capacity_upgrade and not allow_upgrade:
            raise PermissionError("已建议模型能力升级；需宿主已有真实批准，不自动增加费用")
        binding = bindings.get(tier)
        if tier == "deterministic":
            if not isinstance(binding, ProgramBinding):
                raise NotImplementedError("确定性需求缺少 ProgramBinding；不会改用模型执行")
            dispatched = True
            run = platform.program(task_id, binding.operation, binding.callback)
        else:
            if not isinstance(binding, RuntimeBinding):
                raise NotImplementedError(f"{tier} 需求没有显式 RuntimeBinding；不静默降级或换池")
            match = None
            if binding.profile_id is not None:
                match = next((item for item in proposal.matches if item.profile_id == binding.profile_id), None)
                if match is None:
                    raise ValueError("绑定的 profile_id 没有对应公开目录元数据，不能从模型名称补造")
                if match.status in {"incompatible", "unavailable"}:
                    raise ValueError("绑定的模型不满足能力/窗口/预算约束或明确不可用：" + ",".join(match.reasons))
            if features.budget_usd is not None:
                if match is None or match.estimated_cost_usd is None:
                    raise ValueError("预算估算未知；需要明确 profile、单价和输入/输出 token，不把未知当免费")
                if match.estimated_cost_usd > features.budget_usd:
                    raise ValueError("所需能力估算超预算，不静默降级或执行")
            # options 可能包含私有连接信息，不能广播到事件。
            emit("route.selected", {"tier": tier, "runtime": binding.runtime,
                                    "requested_model": binding.model, "profile_id": binding.profile_id,
                                    "fit_status": match.status if match else "unknown",
                                    "estimated_cost_usd": match.estimated_cost_usd if match else None})
            dispatched = True
            run = platform.run(task_id, binding.runtime, model=binding.model, **binding.options)
        persisted = platform.tasks.get_run(run.id)
        if persisted.task_id != task_id:
            raise ValueError("执行入口没有返回选定 Task 的真实 Run，不视为派工成功")
        emit("route.dispatched", {"tier": tier, "run_status": persisted.status,
                                  "automatic_replay": False}, run_id=persisted.id)
        return persisted
    except BaseException as exc:
        emit("route.failed" if dispatched else "route.rejected", {
            "error_type": type(exc).__name__, "automatic_replay": False,
        })
        raise
