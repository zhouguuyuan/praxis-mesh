"""目标到任务 DAG 的离线提案合同；不登记 Mission、不 claim、不派发、不执行验收。

调用方须显式提供目标/验收/角色档案/预留 ID/写域/预算的可信来源；提案是不可信数据。
Python 类型、Agent 名称、提示词和模型声明均不是认证身份或平台权限。无默认提案器、
模型、进程、网络、时钟或 store。只能注入离线 fake 提案器；任意 Python 回调本身不能
由本模块沙箱化。真实执行器、可信身份、运行时隔离、实际工具效果及预算计量均未接入。

预算是包含一次提案、各 SUB 和独立验证的整数资源预留，不是实际用量证明或运行时限额。
验收覆盖只核对显式 AC 引用与非空验证计划，不能证明自然语言目标被完整分解、验收有效
或验证者真实独立。路径只做词法检查；白名单精确匹配，不解析符号链接或授予目录递归写权。
PLANNED 是结构化规划，不是已派发、已完成、已接受的 Mission 或认证凭证。
"""
from __future__ import annotations

from dataclasses import dataclass, field, replace
import re
from typing import Protocol

from AgentOS.coop.workspace import normalize_owned_files, paths_overlap
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.authority.execution_policy import ExecutionRole
from AgentOS.missions.decomposition.tasks import canonical_role, validate_dag


SCHEMA = "agentos.task-dag-proposal/1"
MAX_TASKS = 64
MAX_ITEMS = 128
BOUNDARY = ("仅 PLANNED：未登记、未派发、未执行、未验收；提示词不是权限。"
            "可信身份、沙箱、运行时隔离、实际工具效果及预算计量未完成。")
_TASK_ID = re.compile(r"AGOS-TSK-[0-9]{4}")
_AC_ID = re.compile(r"AC-[1-9][0-9]{0,3}")


class ProposalRejected(ValueError):
    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class Budget:
    tokens: int
    tool_calls: int
    seconds: int


@dataclass(frozen=True)
class PlanningActor:
    agent_id: str
    role: str
    execution_role: ExecutionRole
    capabilities: tuple[str, ...] = ()


@dataclass(frozen=True)
class AcceptanceCriterion:
    criterion_id: str
    description: str
    evidence_required: str


@dataclass(frozen=True)
class ProposalRequest:
    project_id: str
    request_id: str
    plan_version: int
    goal: str
    planner_id: str
    actors: tuple[PlanningActor, ...]
    reserved_task_ids: tuple[str, ...]
    allowed_files: tuple[str, ...]
    acceptance: tuple[AcceptanceCriterion, ...]
    max_tasks: int
    proposal_budget: Budget
    total_budget: Budget


@dataclass(frozen=True)
class VerificationPlan:
    verifier: PlanningActor
    acceptance_ids: tuple[str, ...]
    procedure: str
    budget: Budget


@dataclass(frozen=True)
class PlannedTask:
    task_id: str
    goal: str
    depends_on: tuple[str, ...]
    owner: PlanningActor
    required_capabilities: tuple[str, ...]
    owned_files: tuple[str, ...]
    acceptance_ids: tuple[str, ...]
    budget: Budget
    verification: VerificationPlan


@dataclass(frozen=True)
class PlannedProposal:
    request: ProposalRequest
    tasks: tuple[PlannedTask, ...]
    reserved_budget: Budget
    status: str = field(default="PLANNED", init=False)
    boundary: str = field(default=BOUNDARY, init=False)

    def __bool__(self):
        raise TypeError("规划对象不代表执行成功；请显式检查 status")

    def task_rows(self) -> list[dict]:
        """返回全新待排期投影；OPEN 只是候选初始值，不表示任务已登记或被认领。

        执行消费者必须重新验证全部上下文、当前计划、依赖、拒绝和 lease；不得仅凭此投影执行。
        验收计划仍在 tasks 中，不得把此精简投影当作完成或验证证据。
        """
        return [{"task_id": task.task_id, "goal": task.goal, "depends_on": list(task.depends_on),
                 "owner": {"role": task.owner.role, "agent": task.owner.agent_id},
                 "execution_role": task.owner.execution_role.value, "status": "OPEN",
                 "required_capabilities": list(task.required_capabilities), "owned_files": list(task.owned_files)}
                for task in self.tasks]


class ProposalProvider(Protocol):
    def propose(self, request: ProposalRequest) -> object: ...


def _reject(code, detail):
    raise ProposalRejected(code, detail)


def _text(value, label, *, multiline=False):
    if (type(value) is not str or not value or value != value.strip() or len(value) > 8192
            or any((ord(char) < 32 and (not multiline or char not in "\n\t")) or ord(char) == 127 for char in value)):
        _reject("TEXT_INVALID", f"{label} 必须是有界、非空、无首尾空白的文本")
    return value


def _integer(value, label, maximum=10**9):
    if type(value) is not int or not 1 <= value <= maximum:
        _reject("BUDGET_OR_LIMIT_INVALID", f"{label} 必须是 1..{maximum} 的整数，不能是 bool/浮点数")
    return value


def _budget(value, label):
    if type(value) is not Budget:
        _reject("BUDGET_INVALID", f"{label} 必须显式提供 Budget")
    for name in ("tokens", "tool_calls", "seconds"):
        _integer(getattr(value, name), f"{label}.{name}")
    return value


def _object(value, keys, label):
    if type(value) is not dict or set(value) != set(keys):
        _reject("FIELDS_INVALID", f"{label} 的字段必须完整且仅包含 {sorted(keys)}")
    return value


def _sequence(value, label, *, wire=False, minimum=0, maximum=MAX_ITEMS):
    expected = list if wire else tuple
    if type(value) is not expected or not minimum <= len(value) <= maximum:
        _reject("SEQUENCE_INVALID", f"{label} 必须是长度 {minimum}..{maximum} 的 {expected.__name__}")
    return value


def _strings(value, label, *, wire=False, minimum=0, maximum=MAX_ITEMS):
    values = tuple(_text(item, label) for item in _sequence(value, label, wire=wire, minimum=minimum, maximum=maximum))
    if len(set(values)) != len(values):
        _reject("DUPLICATE", f"{label} 不得重复")
    return tuple(sorted(values))


def _paths(value, label, *, wire=False):
    """白名单与单任务路径都严格拒绝父子重叠，不提供关闭冲突检查的参数。"""
    paths = _strings(value, label, wire=wire, maximum=32)
    try:
        normalized = tuple(normalize_owned_files(list(paths)))
    except AgentOSError as exc:
        raise ProposalRejected("PATH_INVALID", f"{label}: {exc}") from exc
    if len(normalized) != len(paths):
        _reject("PATH_DUPLICATE", f"{label} 含规范化后重复路径")
    if any(paths_overlap(left, right) for i, left in enumerate(normalized) for right in normalized[i + 1:]):
        _reject("PATH_REDUNDANT", f"{label} 不能同时声明父路径和子路径")
    return normalized


def _role(value):
    _text(value, "role")
    try:
        return canonical_role(value)
    except AgentOSError as exc:
        raise ProposalRejected("ROLE_INVALID", str(exc)) from exc


def _task_id(value):
    _text(value, "task_id")
    if not _TASK_ID.fullmatch(value) or int(value[-4:]) == 0:
        _reject("TASK_ID_INVALID", "新提案只接受 AGOS-TSK-0001..9999；本模块不分配全局 ID")
    return value


def validate_request(request: ProposalRequest) -> ProposalRequest:
    """在调用提案器之前验证可信输入的结构，不从环境、模型或提示词推断授权。"""
    if type(request) is not ProposalRequest:
        _reject("REQUEST_INVALID", "必须显式提供 ProposalRequest；类型不证明其来源可信")
    for name in ("project_id", "request_id", "planner_id"):
        _text(getattr(request, name), name)
    _text(request.goal, "goal", multiline=True)
    _integer(request.plan_version, "plan_version")
    _integer(request.max_tasks, "max_tasks", MAX_TASKS)
    _budget(request.proposal_budget, "proposal_budget")
    _budget(request.total_budget, "total_budget")
    if any(getattr(request.total_budget, name) < getattr(request.proposal_budget, name) + 2
           for name in ("tokens", "tool_calls", "seconds")):
        _reject("BUDGET_EXCEEDED", "总预算至少须预留一次提案、一个 SUB 和独立验证")
    reserved = _strings(request.reserved_task_ids, "reserved_task_ids", minimum=1, maximum=MAX_TASKS)
    for value in reserved:
        _task_id(value)
    if request.max_tasks > len(reserved):
        _reject("TASK_LIMIT_INVALID", "max_tasks 不得超过调用方显式预留的 ID 数量")
    files = _paths(request.allowed_files, "allowed_files")
    actors = {}
    for actor in _sequence(request.actors, "actors", minimum=3):
        if type(actor) is not PlanningActor or type(actor.execution_role) is not ExecutionRole:
            _reject("ACTOR_INVALID", "角色档案必须显式给出，执行角色必须是 Enum")
        aid, role = _text(actor.agent_id, "agent_id"), _role(actor.role)
        if aid in actors:
            _reject("DUPLICATE", "角色档案 ID 重复")
        if ((actor.execution_role is ExecutionRole.SUPER and role != "MISSION_OWNER")
                or (actor.execution_role is ExecutionRole.VERIFIER and role != "INDEPENDENT_VERIFIER")
                or (actor.execution_role is ExecutionRole.SUB and role not in ("DOMAIN_ENGINEER", "INTEGRATION_OWNER", "CHALLENGER"))):
            _reject("ROLE_MISMATCH", "本提案合同中的工程职责与执行角色不匹配")
        actors[aid] = replace(actor, role=role, capabilities=_strings(actor.capabilities, "capabilities", maximum=32))
    planner = actors.get(request.planner_id)
    if planner is None or planner.execution_role is not ExecutionRole.SUPER:
        _reject("PLANNER_INVALID", "编排方必须对应显式 SUPER 档案；不是执行授权")
    if not all(any(actor.execution_role is role for actor in actors.values()) for role in (ExecutionRole.SUB, ExecutionRole.VERIFIER)):
        _reject("ACTOR_MISSING", "须有 SUB 与独立 VERIFIER 候选，不能只靠提案自报角色")
    acceptance = {}
    for criterion in _sequence(request.acceptance, "acceptance", minimum=1, maximum=64):
        if type(criterion) is not AcceptanceCriterion:
            _reject("ACCEPTANCE_INVALID", "验收项必须是 AcceptanceCriterion")
        cid = _text(criterion.criterion_id, "criterion_id")
        if not _AC_ID.fullmatch(cid) or cid in acceptance:
            _reject("ACCEPTANCE_INVALID", "验收 ID 必须是唯一的 AC-正整数")
        _text(criterion.description, "acceptance.description", multiline=True)
        _text(criterion.evidence_required, "acceptance.evidence_required", multiline=True)
        acceptance[cid] = criterion
    return replace(request, actors=tuple(actors[key] for key in sorted(actors)), reserved_task_ids=reserved,
                   allowed_files=files, acceptance=tuple(acceptance[key] for key in sorted(acceptance)))


def _wire_budget(value, label):
    row = _object(value, ("tokens", "tool_calls", "seconds"), label)
    return _budget(Budget(**row), label)


def _acceptance_ids(value, known, label):
    ids = _strings(value, label, wire=True, minimum=1, maximum=64)
    if not set(ids) <= known:
        _reject("ACCEPTANCE_UNKNOWN", f"{label} 含未定义的验收项")
    return ids


def validate_proposal(payload: object, *, request: ProposalRequest) -> PlannedProposal:
    """全有或全无地返回不可变规划值；不保留未验证原始 payload，不产生任何 I/O。"""
    request = validate_request(request)
    root = _object(payload, ("schema", "status", "project_id", "request_id", "plan_version", "goal", "tasks"), "proposal")
    if (type(root["schema"]) is not str or root["schema"] != SCHEMA
            or type(root["status"]) is not str or root["status"] != "PROPOSED"):
        _reject("PROPOSAL_STATUS_INVALID", "只接受本 schema 的 PROPOSED，不接受自报派发/成功")
    for name in ("project_id", "request_id", "plan_version", "goal"):
        if type(root[name]) is not type(getattr(request, name)) or root[name] != getattr(request, name):
            _reject("REQUEST_MISMATCH", f"proposal.{name} 必须绑定原始请求，不得重写目标或预算上下文")
    actors = {actor.agent_id: actor for actor in request.actors}
    known_ac = {criterion.criterion_id for criterion in request.acceptance}
    tasks, covered = {}, set()
    fields = ("task_id", "goal", "depends_on", "owner_id", "owner_role", "execution_role",
              "required_capabilities", "owned_files", "acceptance_ids", "budget", "verification")
    for row in _sequence(root["tasks"], "tasks", wire=True, minimum=1, maximum=request.max_tasks):
        _object(row, fields, "task")
        tid = _task_id(row["task_id"])
        if tid in tasks:
            _reject("DUPLICATE", "Task ID 重复")
        if tid not in request.reserved_task_ids:
            _reject("TASK_ID_UNRESERVED", "Task ID 不在调用方预留集合中")
        owner = actors.get(_text(row["owner_id"], "owner_id"))
        if (owner is None or owner.execution_role is not ExecutionRole.SUB
                or type(row["execution_role"]) is not str or row["execution_role"] != "SUB"
                or _role(row["owner_role"]) != owner.role):
            _reject("DOER_ROLE_INVALID", "实施节点必须对应可信输入中的 SUB 档案，不能自报 SUPER")
        capabilities = _strings(row["required_capabilities"], "required_capabilities", wire=True, maximum=32)
        if not set(capabilities) <= set(owner.capabilities):
            _reject("CAPABILITY_MISSING", "计划实施者缺少所需能力")
        files = _paths(row["owned_files"], "owned_files", wire=True)
        if not set(files) <= set(request.allowed_files):
            _reject("PATH_OUT_OF_SCOPE", "独占路径必须精确落在调用方白名单内，不隐含目录递归授权")
        acceptance_ids = _acceptance_ids(row["acceptance_ids"], known_ac, "task.acceptance_ids")
        verification = _object(row["verification"], ("verifier_id", "execution_role", "owner_role", "acceptance_ids",
                                                      "procedure", "evidence_required", "budget"), "verification")
        verifier = actors.get(_text(verification["verifier_id"], "verifier_id"))
        if (verifier is None or verifier.agent_id == owner.agent_id
                or verifier.execution_role is not ExecutionRole.VERIFIER or verifier.role != "INDEPENDENT_VERIFIER"
                or type(verification["execution_role"]) is not str or verification["execution_role"] != "VERIFIER"
                or _role(verification["owner_role"]) != verifier.role):
            _reject("VERIFIER_NOT_INDEPENDENT", "独立验证必须引用不同的显式只读 VERIFIER 档案")
        verified_ac = _acceptance_ids(verification["acceptance_ids"], known_ac, "verification.acceptance_ids")
        if verified_ac != acceptance_ids or verification["evidence_required"] is not True:
            _reject("VERIFICATION_INCOMPLETE", "独立验证必须覆盖该任务全部验收项且明确要求证据")
        verification_plan = VerificationPlan(verifier, verified_ac,
            _text(verification["procedure"], "verification.procedure", multiline=True), _wire_budget(verification["budget"], "verification.budget"))
        tasks[tid] = PlannedTask(tid, _text(row["goal"], "task.goal", multiline=True),
            _strings(row["depends_on"], "depends_on", wire=True, maximum=MAX_TASKS), owner, capabilities, files,
            acceptance_ids, _wire_budget(row["budget"], "task.budget"), verification_plan)
        covered.update(acceptance_ids)
    if covered != known_ac:
        _reject("ACCEPTANCE_UNCOVERED", "任务集合未覆盖用户给定的全部验收项")
    try:
        validate_dag([{"task_id": task.task_id, "status": "OPEN", "depends_on": list(task.depends_on)} for task in tasks.values()])
    except AgentOSError as exc:
        raise ProposalRejected("DAG_INVALID", str(exc)) from exc
    # 已由共用验证器证明无缺失/环；按层推进计算传递依赖，不递归且不自动补边。
    ancestors, ordered = {}, []
    while len(ordered) < len(tasks):
        ready = sorted(tid for tid, task in tasks.items() if tid not in ancestors and set(task.depends_on) <= ancestors.keys())
        if not ready:
            _reject("DAG_INVALID", "拓扑推进失败；不修补或忽略非法依赖")
        for tid in ready:
            deps = tasks[tid].depends_on
            ancestors[tid] = set(deps).union(*(ancestors[dep] for dep in deps))
            ordered.append(tasks[tid])
    for i, left in enumerate(ordered):
        for right in ordered[i + 1:]:
            if left.task_id not in ancestors[right.task_id] and any(paths_overlap(a, b) for a in left.owned_files for b in right.owned_files):
                _reject("PATH_CONFLICT", f"{left.task_id} 与 {right.task_id} 独占路径重叠但无依赖顺序")
    costs = [request.proposal_budget, *(task.budget for task in ordered), *(task.verification.budget for task in ordered)]
    total = Budget(*(sum(getattr(cost, name) for cost in costs) for name in ("tokens", "tool_calls", "seconds")))
    if any(getattr(total, name) > getattr(request.total_budget, name) for name in ("tokens", "tool_calls", "seconds")):
        _reject("BUDGET_EXCEEDED", "提案、全部 SUB 与独立验证的合计预留超出调用方总预算")
    return PlannedProposal(request, tuple(ordered), total)


def propose(request: ProposalRequest, *, proposer: ProposalProvider) -> PlannedProposal:
    """仅调用一次注入的离线 fake 提案器；失败不重试、不修补坏提案、不调用 executor。"""
    request = validate_request(request)
    try:
        payload = proposer.propose(request)
    except Exception as exc:
        raise ProposalRejected("PROPOSER_FAILED", "注入的提案器失败；未自动重试或派发") from exc
    return validate_proposal(payload, request=request)
