"""独立的单机原子调度/租约原型，不接入现有 Mission 数据库或生产状态。

设计：一个显式指定的新文件聚合计划、任务、Agent 档案、租约、generation 高水位、
成功请求 ID 和逻辑时间。专用 local_store_io 在控制器新建的私有目录中，使用
目录 fd、NOFOLLOW、单链接常规文件与固定锁 inode 实现串行读改写和原子替换。
重开须提供控制器保存的 StoreIdentity，不允许仅凭路径/盘上 JSON 自动认领。
业务拒绝与提交点前失败不提交业务字段；rename 后失败为 COMMIT_UNCERTAIN，
不能谎称回滚。身份/链接异常会留下阻断标志，禁止自动重建锁或重置世代。

仅承诺可信控制器独占目录、遵循同一协议的单机参与方之间串行化。没有对任意
同 UID/root 写者的竞态安全证明；不可信共享目录、生产接入仍阻断。不能用一次
realpath 检查代替身份或隔离。目录 fd 及链接检查不能解决整目录复制/状态回滚，
这些仍依赖控制器持久保护身份收据和目录。不同 store 身份之间没有全局互斥。
路径和 StoreIdentity 必须显式给出，没有默认状态根、模型名或环境变量身份来源。
调用方负责提供计划/档案的可信来源和当前时间；这些本地 JSON 不是认证凭证。

本地 DONE 仅为此原型的依赖状态，不是 Mission 验收结论。租约不是平台权限，
不会启动 Worker 或写入业务文件，也不会撤销/覆盖平台拒绝。仍无可信控制器、
安全沙箱或 Hook 接入；外部执行的原子派发、真实时钟与进程 fencing 均未实现。
成功请求 ID 跨计划版本永久去重；失败不消耗 ID。续期提升 generation，旧句柄
失效。过期在成功事务中物化；失败不会顺便提交过期清理。逻辑时间只增不减。
"""
from __future__ import annotations

from dataclasses import dataclass
import copy
import errno
import math
from pathlib import Path

from AgentOS.coop import workspace
from AgentOS.coop.local_store_io import DirectoryStore, StoreIdentity, StoreIOError, StoreCommitUncertain
from AgentOS.core.errors import AgentOSError
from AgentOS.governance.authority.execution_policy import ExecutionRole
from AgentOS.missions.decomposition import tasks as task_contract


SCHEMA = "agentos.local-lease-prototype/1"
MAX_TTL_SECONDS = 3600


class LeaseRejected(AgentOSError):
    """可审查的拒绝代码；异常意味着本次事务没有提交。"""

    def __init__(self, code: str, detail: str):
        self.code = code
        super().__init__(f"{code}: {detail}")


@dataclass(frozen=True)
class LocalTask:
    task_id: str
    required_role: str = "DOMAIN_ENGINEER"
    execution_role: ExecutionRole = ExecutionRole.SUB
    required_capabilities: tuple[str, ...] = ()
    owned_files: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    status: str = "OPEN"


@dataclass(frozen=True)
class LocalAgent:
    agent_id: str
    role: str = "DOMAIN_ENGINEER"
    execution_role: ExecutionRole = ExecutionRole.SUB
    capabilities: tuple[str, ...] = ()
    status: str = "IDLE"


@dataclass(frozen=True)
class LocalPlan:
    project_id: str
    plan_id: str
    version: int
    tasks: tuple[LocalTask, ...]
    agents: tuple[LocalAgent, ...]


@dataclass(frozen=True)
class LeaseHandle:
    """精确绑定租约记录的引用，不是不可伪造的 bearer token 或身份认证。"""

    lease_id: str
    project_id: str
    plan_id: str
    plan_version: int
    task_id: str
    agent_id: str
    generation: int
    expires_at: float
    execution_role: ExecutionRole
    owned_files: tuple[str, ...]


def _reject(code: str, detail: str):
    raise LeaseRejected(code, detail)


def _text(value, label: str) -> str:
    if (not isinstance(value, str) or not value or value != value.strip() or len(value) > 128
            or any(ord(char) < 32 or ord(char) == 127 for char in value)):
        _reject("INVALID_INPUT", f"{label} 必须是明确的非空标识")
    return value


def _integer(value, label: str, *, minimum: int = 1) -> int:
    if type(value) is not int or value < minimum:
        _reject("INVALID_INPUT", f"{label} 必须是 >= {minimum} 的整数")
    return value


def _number(value, label: str) -> float:
    try:
        valid = type(value) in (int, float) and math.isfinite(value)
    except OverflowError:
        valid = False
    if not valid:
        _reject("INVALID_INPUT", f"{label} 必须是有限时间数值")
    return value


def _strings(values, label: str) -> list[str]:
    if type(values) is not tuple:
        _reject("INVALID_INPUT", f"{label} 必须是不可变字符串元组")
    return sorted({_text(value, label) for value in values})


def _expiry(now, ttl):
    _number(ttl, "ttl_seconds")
    if not 0 < ttl <= MAX_TTL_SECONDS:
        _reject("INVALID_TTL", f"ttl_seconds 须在 (0, {MAX_TTL_SECONDS}] 内")
    expiry = _number(now + ttl, "expires_at")
    if expiry <= now:
        _reject("INVALID_TTL", "时间精度不足以表示有效到期时间")
    return expiry


def _canonical_plan(plan: LocalPlan) -> dict:
    if type(plan) is not LocalPlan:
        _reject("INVALID_PLAN", "必须显式提供 LocalPlan，不从环境或现有数据库推断")
    _text(plan.project_id, "project_id")
    _text(plan.plan_id, "plan_id")
    _integer(plan.version, "plan_version")
    if type(plan.tasks) is not tuple or type(plan.agents) is not tuple:
        _reject("INVALID_PLAN", "tasks/agents 必须是元组")
    rows, profiles = [], {}
    for task in plan.tasks:
        if type(task) is not LocalTask or type(task.execution_role) is not ExecutionRole:
            _reject("INVALID_PLAN", "Task 或执行角色不合法")
        _text(task.task_id, "task_id")
        # 复用现有 DAG/职责/路径契约；这里只生成独立原型记录，不读写 Mission。
        paths = workspace.normalize_owned_files(_strings(task.owned_files, "owned_files"))
        if paths and task.execution_role is not ExecutionRole.SUB:
            _reject("INVALID_PLAN", "SUPER/VERIFIER 不能获得实施写域")
        rows.append({"task_id": task.task_id, "status": task.status,
                     "owner": {"role": task_contract.canonical_role(task.required_role)},
                     "execution_role": task.execution_role.value,
                     "depends_on": _strings(task.depends_on, "depends_on"),
                     "required_capabilities": _strings(task.required_capabilities, "required_capabilities"),
                     "owned_files": paths})
    task_contract.validate_dag(rows)
    for agent in plan.agents:
        if type(agent) is not LocalAgent or type(agent.execution_role) is not ExecutionRole:
            _reject("INVALID_PLAN", "Agent 或执行角色不合法")
        agent_id = _text(agent.agent_id, "agent_id")
        if agent_id in profiles or agent.status not in ("IDLE", "UNAVAILABLE"):
            _reject("INVALID_PLAN", "Agent 重复或可用状态不合法")
        profiles[agent_id] = {"role": task_contract.canonical_role(agent.role),
                              "execution_role": agent.execution_role.value, "status": agent.status,
                              "capabilities": _strings(agent.capabilities, "capabilities")}
    return {"project_id": plan.project_id, "plan_id": plan.plan_id, "version": plan.version,
            "tasks": {row["task_id"]: row for row in rows}, "agents": profiles}


def _validate_state(state):
    if not isinstance(state, dict) or state.get("schema") != SCHEMA:
        _reject("STORE_SCHEMA", "不是本地租约原型文件；拒绝写入其他状态或数据库")
    for key in ("plan", "leases", "generations", "requests"):
        if not isinstance(state.get(key), dict):
            _reject("STORE_INVALID", f"缺少合法的 {key}")
    _number(state.get("last_now"), "last_now")
    _integer(state.get("serial"), "serial", minimum=0)
    plan = state["plan"]
    _text(plan.get("project_id"), "project_id")
    _text(plan.get("plan_id"), "plan_id")
    _integer(plan.get("version"), "plan_version")
    if not isinstance(plan.get("tasks"), dict) or not isinstance(plan.get("agents"), dict):
        _reject("STORE_INVALID", "计划任务/Agent 表不合法")
    task_contract.validate_dag(list(plan["tasks"].values()))
    for task_id, task in plan["tasks"].items():
        if task_id != task["task_id"]:
            _reject("STORE_INVALID", "Task 键与记录不一致")
        _integer(state["generations"].get(task_id, 0), "generation", minimum=0)
        task_contract.canonical_role(task["owner"]["role"])
        if task["execution_role"] not in {role.value for role in ExecutionRole}:
            _reject("STORE_INVALID", "任务执行角色不合法")
        if (not isinstance(task["required_capabilities"], list)
                or any(not isinstance(cap, str) or not cap for cap in task["required_capabilities"])):
            _reject("STORE_INVALID", "任务能力需求不合法")
        if workspace.normalize_owned_files(task["owned_files"]) != task["owned_files"]:
            _reject("STORE_INVALID", "持久路径未规范化")
    for agent_id, agent in plan["agents"].items():
        _text(agent_id, "agent_id")
        if not isinstance(agent, dict):
            _reject("STORE_INVALID", "Agent 档案不是对象")
        task_contract.canonical_role(agent["role"])
        if (agent["execution_role"] not in {role.value for role in ExecutionRole}
                or agent["status"] not in ("IDLE", "UNAVAILABLE")
                or not isinstance(agent["capabilities"], list)
                or any(not isinstance(cap, str) or not cap for cap in agent["capabilities"])):
            _reject("STORE_INVALID", "Agent 角色/能力/状态不合法")
    for task_id, generation in state["generations"].items():
        # 高水位独立于当前任务定义保存，不随计划版本更新而重置。
        _text(task_id, "generation.task_id")
        _integer(generation, "generation", minimum=0)
    for request_id, receipt in state["requests"].items():
        _text(request_id, "request_id")
        if not isinstance(receipt, dict) or receipt.get("kind") not in ("ACQUIRE", "RENEW", "RELEASE", "COMPLETE", "REPLACE_PLAN", "CONTROLLER"):
            _reject("STORE_INVALID", "成功请求账本不合法")
        _number(receipt.get("at"), "request.at")
    if "controller" in state:
        controller = state["controller"]
        if not isinstance(controller, dict) or not isinstance(controller.get("runs"), dict):
            _reject("STORE_INVALID", "控制器运行账本不合法")
        for record in controller["runs"].values():
            if not isinstance(record, dict):
                _reject("STORE_INVALID", "控制器运行记录不合法")
            intent = record.get("claim_intent")
            if intent is not None:
                if not isinstance(intent, dict) or not isinstance(intent.get("dispatch_targets"), list):
                    _reject("STORE_INVALID", "已认领意图格式不合法")
                for key in ("project_id", "plan_id", "task_id", "agent_id", "lease_id"):
                    _text(intent.get(key), f"claim_intent.{key}")
                _integer(intent.get("plan_version"), "claim_intent.plan_version")
                _integer(intent.get("generation"), "claim_intent.generation")
                _number(intent.get("expires_at"), "claim_intent.expires_at")
                if (intent.get("execution_role") not in {role.value for role in ExecutionRole}
                        or workspace.normalize_owned_files(intent.get("owned_files")) != intent.get("owned_files")
                        or any(intent[key] != record.get(key) for key in ("task_id", "lease_id", "generation"))):
                    _reject("STORE_INVALID", "已认领意图与运行绑定不一致")
                for target in intent["dispatch_targets"]:
                    if (not isinstance(target, dict) or target.get("project_id") != intent["project_id"]
                            or target.get("role") not in (ExecutionRole.SUB.value, ExecutionRole.VERIFIER.value)
                            or target.get("task_id") == intent["task_id"]
                            or intent["execution_role"] != ExecutionRole.SUPER.value):
                        _reject("STORE_INVALID", "已认领派发意图不合法")
                    _text(target.get("task_id"), "claim_intent.target.task_id")
            reservation = record.get("verification_reservation")
            if reservation is not None:
                if (not isinstance(reservation, dict)
                        or reservation.get("status") not in ("ACTIVE", "RELEASED")):
                    _reject("STORE_INVALID", "验收资源预留不合法")
                _text(reservation.get("agent_id"), "verification.agent_id")
                _number(reservation.get("expires_at"), "verification.expires_at")
    for lease_id, lease in state["leases"].items():
        if not isinstance(lease, dict) or lease.get("status") not in ("ACTIVE", "EXPIRED", "RELEASED", "COMPLETED"):
            _reject("STORE_INVALID", "租约记录不合法")
        _number(lease.get("expires_at"), "expires_at")
        _integer(lease.get("generation"), "generation")
        _integer(lease.get("plan_version"), "plan_version")
        if (lease.get("lease_id") != lease_id or lease.get("project_id") != plan["project_id"]
                or lease.get("plan_id") != plan["plan_id"] or lease["plan_version"] > plan["version"]
                or lease.get("task_id") not in plan["tasks"]
                or lease["generation"] > state["generations"].get(lease["task_id"], 0)
                or lease.get("execution_role") not in {role.value for role in ExecutionRole}):
            _reject("STORE_INVALID", "租约绑定或世代高水位不一致")
        _text(lease.get("agent_id"), "lease.agent_id")
        if workspace.normalize_owned_files(lease["owned_files"]) != lease["owned_files"]:
            _reject("STORE_INVALID", "租约路径未规范化")


def _claim_intents(state):
    return {run_id: ("claim_intent" in record, copy.deepcopy(record.get("claim_intent")))
            for run_id, record in state.get("controller", {}).get("runs", {}).items()}


def _preserve_claim_intents(previous, state):
    current = _claim_intents(state)
    if any(run_id not in current or current[run_id] != intent for run_id, intent in previous.items()):
        _reject("CLAIM_INTENT_IMMUTABLE", "已存在 run 的认领意图不可替换、删除或补认")


def _denial_blocks(state, task_id):
    """持久任务拒绝沿依赖链阻断；不改写历史 DONE 或伪造后继任务的独立拒绝证据。"""
    denied = set(state.get("controller", {}).get("denied_tasks", ()))
    pending, seen = [task_id], set()
    while pending:
        current = pending.pop()
        if current in denied:
            return True
        if current not in seen:
            seen.add(current)
            pending.extend(state["plan"]["tasks"][current]["depends_on"])
    return False


def _dependencies_ready(state, task_id):
    return (not _denial_blocks(state, task_id)
            and all(state["plan"]["tasks"][dep]["status"] == "DONE"
                    for dep in state["plan"]["tasks"][task_id]["depends_on"]))


def _live(lease, now) -> bool:
    return lease["status"] == "ACTIVE" and lease["expires_at"] > now


def _verification_agents(state, now):
    """同一聚合文件中的离线验收占用；失败/崩溃不提前释放，按绑定到期失效。"""
    return {reservation["agent_id"]
            for record in state.get("controller", {}).get("runs", {}).values()
            for reservation in (record.get("verification_reservation"),)
            if reservation and reservation["status"] == "ACTIVE" and reservation["expires_at"] > now}


def _handle(row) -> LeaseHandle:
    return LeaseHandle(
        lease_id=row["lease_id"], project_id=row["project_id"], plan_id=row["plan_id"],
        plan_version=row["plan_version"], task_id=row["task_id"], agent_id=row["agent_id"],
        generation=row["generation"], expires_at=row["expires_at"],
        execution_role=ExecutionRole(row["execution_role"]), owned_files=tuple(row["owned_files"]),
    )


class LocalLeaseStore:
    """显式指定全新私有目录；构造不写盘，重开须有控制器身份收据。"""

    def __init__(self, path: str | Path, *, identity: StoreIdentity | None = None):
        self._io = self._io_call(lambda: DirectoryStore(path, identity))
        self.directory = self._io.path
        self.path = str(Path(self.directory) / "state.json")  # 仅供离线检查；I/O 不依赖此路径。

    @property
    def identity(self) -> StoreIdentity | None:
        return self._io.identity

    @staticmethod
    def _io_call(operation):
        try:
            return operation()
        except StoreCommitUncertain:
            raise  # 不能转成声称未提交的 LeaseRejected。
        except StoreIOError as exc:
            raise LeaseRejected(exc.code, str(exc)) from exc
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise LeaseRejected("STORE_ALIAS", "路径含软链接或非目录，拒绝跟随") from exc
            raise

    def initialize(self, plan: LocalPlan, *, now: float) -> dict:
        """仅创建全新私有目录；初始化后调用方须持久保存 identity。"""
        canonical = _canonical_plan(plan)
        _number(now, "now")
        state = {"schema": SCHEMA, "plan": canonical, "leases": {}, "generations": {},
                 "requests": {}, "serial": 0, "last_now": now}
        return self._io_call(lambda: self._io.create(state))

    def snapshot(self) -> dict:
        state = self._io_call(self._io.read)
        _validate_state(state)
        return state

    def _transaction(self, *, project_id, plan_id, plan_version, request_id, now, kind, apply):
        def mutate(state):
            _validate_state(state)
            _number(now, "now")
            if now < state["last_now"]:
                _reject("TIME_REGRESSION", "不得用倒退的逻辑时间复活租约")
            _text(request_id, "request_id")
            if request_id in state["requests"]:
                _reject("REPLAY", "成功请求 ID 不可重放，包括跨操作/计划版本重放")
            plan = state["plan"]
            _integer(plan_version, "plan_version")
            if (project_id, plan_id, plan_version) != (plan["project_id"], plan["plan_id"], plan["version"]):
                _reject("PLAN_MISMATCH", "项目、计划或版本不匹配当前锁内状态")
            intents = _claim_intents(state)
            result = apply(state)
            _preserve_claim_intents(intents, state)
            if kind != "ACQUIRE" and _claim_intents(state) != intents:
                _reject("CLAIM_INTENT_IMMUTABLE", "仅 acquire 事务可以创建已认领意图")
            # 只在整次操作成功时一起提交清理、时间和重放账本。
            for lease in state["leases"].values():
                if lease["status"] == "ACTIVE" and lease["expires_at"] <= now:
                    lease["status"] = "EXPIRED"
            state["last_now"] = now
            state["requests"][request_id] = {"kind": kind, "at": now}
            _validate_state(state)
            return result
        _, result = self._io_call(lambda: self._io.update(mutate))
        return result

    def _controller_block(self):
        """离线控制器在动作结果无法安全记账时隔离该 store；无自动解除接口。"""
        def block():
            try:
                with self._io._locked() as (directory_fd, _lock, _state, _record):
                    self._io._poison(directory_fd)
            finally:
                self._io._blocked = True
        return self._io_call(block)

    def _controller_update(self, *, request_id: str, now: float, apply):
        """仅离线控制器使用的同文件事务；不因计划已变更而丢失拒绝记录。

        回调只改控制器记录，不得调用执行器或改变计划、租约、请求与世代字段。
        """
        def mutate(state):
            _validate_state(state)
            _number(now, "now")
            if now < state["last_now"]:
                _reject("TIME_REGRESSION", "控制器记录也必须使用不倒退的时间")
            _text(request_id, "request_id")
            if request_id in state["requests"]:
                _reject("REPLAY", "成功请求 ID 不可重放")
            protected = copy.deepcopy({key: value for key, value in state.items() if key != "controller"})
            intents = _claim_intents(state)
            result = apply(state)
            _preserve_claim_intents(intents, state)
            if _claim_intents(state) != intents:
                _reject("CLAIM_INTENT_IMMUTABLE", "仅 acquire 事务可以创建已认领意图")
            if protected != {key: value for key, value in state.items() if key != "controller"}:
                _reject("CONTROLLER_MUTATION", "控制器记录事务不得改写租约/计划真源")
            state["last_now"] = now
            state["requests"][request_id] = {"kind": "CONTROLLER", "at": now}
            _validate_state(state)
            return result
        _, result = self._io_call(lambda: self._io.update(mutate))
        return result

    def acquire(self, *, project_id: str, plan_id: str, plan_version: int,
                task_id: str, agent_id: str, expected_generation: int,
                request_id: str, now: float, ttl_seconds: float, _transition=None) -> LeaseHandle:
        """锁内校验并授予；_transition 仅供离线控制器原子追加本地记录。

        组合回调不得执行外部动作；它抛错时，租约和组合记录一起不提交。
        此扩展不是向不可信调用者授予修改状态的安全接口。
        """
        def apply(state):
            plan = state["plan"]
            _integer(expected_generation, "expected_generation", minimum=0)
            _text(task_id, "task_id")
            _text(agent_id, "agent_id")
            if task_id not in plan["tasks"] or agent_id not in plan["agents"]:
                _reject("UNKNOWN_RESOURCE", "Task/Agent 不存在于当前计划")
            generation = state["generations"].get(task_id, 0)
            if expected_generation != generation:
                _reject("STALE_GENERATION", "请求的世代高水位已过期")
            task, agent = plan["tasks"][task_id], plan["agents"][agent_id]
            if task["status"] != "OPEN":
                _reject("TASK_NOT_OPEN", "只有 OPEN 任务可以获取租约")
            if _denial_blocks(state, task_id):
                _reject("PLATFORM_DENIED", "任务或依赖链已有持久拒绝")
            if not _dependencies_ready(state, task_id):
                _reject("DEPENDENCY_NOT_DONE", "全部直接前置任务必须已 DONE 且依赖链无持久拒绝")
            if (task_contract.canonical_role(task["owner"]["role"]) != task_contract.canonical_role(agent["role"])
                    or task["execution_role"] != agent["execution_role"]):
                _reject("ROLE_MISMATCH", "工程职责或执行角色不匹配，不允许模型名替代角色")
            if agent["execution_role"] not in {role.value for role in ExecutionRole}:
                _reject("ROLE_MISMATCH", "执行角色不合法")
            if not set(task["required_capabilities"]) <= set(agent["capabilities"]):
                _reject("CAPABILITY_MISMATCH", "Agent 缺少任务要求的能力")
            if agent["status"] != "IDLE":
                _reject("AGENT_UNAVAILABLE", "Agent 档案不可用")
            if agent_id in _verification_agents(state, now):
                _reject("AGENT_VERIFYING", "Agent 已被活跃验收预留独占")
            paths = workspace.normalize_owned_files(task["owned_files"])
            for lease in state["leases"].values():
                if not _live(lease, now):
                    continue
                if lease["task_id"] == task_id:
                    _reject("TASK_LEASED", "任务已有活跃租约")
                if lease["agent_id"] == agent_id:
                    _reject("AGENT_LEASED", "Agent 已被其他活跃任务占用")
                if any(workspace.paths_overlap(left, right) for left in paths for right in lease["owned_files"]):
                    _reject("PATH_CONFLICT", "规范化拥有路径与其他活跃任务冲突")
            expires_at = _expiry(now, ttl_seconds)
            state["serial"] += 1
            generation += 1
            lease_id = f"local-lease-{state['serial']}"
            row = {"lease_id": lease_id, "project_id": project_id, "plan_id": plan_id,
                   "plan_version": plan_version, "task_id": task_id, "agent_id": agent_id,
                   "generation": generation, "expires_at": expires_at,
                   "execution_role": agent["execution_role"], "owned_files": paths, "status": "ACTIVE"}
            state["leases"][lease_id] = row
            state["generations"][task_id] = generation
            handle = _handle(row)
            if _transition is not None:
                _transition(state, handle)
            return handle
        return self._transaction(project_id=project_id, plan_id=plan_id, plan_version=plan_version,
                                 request_id=request_id, now=now, kind="ACQUIRE", apply=apply)

    def _change(self, handle: LeaseHandle, *, request_id, now, kind, ttl_seconds=None, _transition=None):
        if type(handle) is not LeaseHandle:
            _reject("HANDLE_INVALID", "必须提供完整租约句柄，不能仅传 Task/Agent 名称")
        def apply(state):
            _integer(handle.generation, "generation")
            _integer(handle.plan_version, "plan_version")
            _number(handle.expires_at, "expires_at")
            if (type(handle.owned_files) is not tuple
                    or any(not isinstance(path, str) for path in handle.owned_files)):
                _reject("HANDLE_INVALID", "句柄拥有路径必须是字符串元组")
            if type(handle.execution_role) is not ExecutionRole:
                _reject("HANDLE_INVALID", "句柄执行角色不是枚举")
            row = state["leases"].get(handle.lease_id)
            if row is None or _handle(row) != handle:
                _reject("STALE_HANDLE", "句柄字段、到期或 generation 与当前租约不一致")
            if state["generations"].get(handle.task_id) != handle.generation:
                _reject("STALE_GENERATION", "旧世代不能操作新租约")
            if not _live(row, now):
                _reject("LEASE_INACTIVE", "租约已到期或已进入终态")
            if kind in ("RENEW", "COMPLETE"):
                if _denial_blocks(state, handle.task_id):
                    _reject("PLATFORM_DENIED", "任务或依赖链已有持久拒绝，不得续期或完成")
                if not _dependencies_ready(state, handle.task_id):
                    _reject("DEPENDENCY_NOT_DONE", "完成/续期前依赖须仍为 DONE 且未被拒绝")
            if kind == "RENEW":
                expires_at = _expiry(now, ttl_seconds)
                if expires_at <= row["expires_at"]:
                    _reject("RENEW_NOT_EXTENDED", "续期必须延长到期时间")
                row["generation"] += 1
                row["expires_at"] = expires_at
                state["generations"][handle.task_id] = row["generation"]
            else:
                row["status"] = "COMPLETED" if kind == "COMPLETE" else "RELEASED"
                if kind == "COMPLETE":
                    state["plan"]["tasks"][handle.task_id]["status"] = "DONE"
            result = _handle(row)
            if _transition is not None:
                _transition(state, result)
            return result
        return self._transaction(project_id=handle.project_id, plan_id=handle.plan_id,
                                 plan_version=handle.plan_version, request_id=request_id, now=now,
                                 kind=kind, apply=apply)

    def renew(self, handle: LeaseHandle, *, request_id: str, now: float, ttl_seconds: float) -> LeaseHandle:
        return self._change(handle, request_id=request_id, now=now, kind="RENEW", ttl_seconds=ttl_seconds)

    def release(self, handle: LeaseHandle, *, request_id: str, now: float) -> LeaseHandle:
        return self._change(handle, request_id=request_id, now=now, kind="RELEASE")

    def complete(self, handle: LeaseHandle, *, request_id: str, now: float, _transition=None) -> LeaseHandle:
        """仅推进本地依赖状态；不是外部测试通过或 Mission 完成的证据。"""
        return self._change(handle, request_id=request_id, now=now, kind="COMPLETE", _transition=_transition)

    def replace_plan(self, plan: LocalPlan, *, expected_version: int, request_id: str, now: float) -> dict:
        """锁内 CAS 修订；保留历史世代、请求与原完成租约记录。

        DONE 任务的规范化完整定义（含全部执行字段和依赖）不可更改；
        仅规范化等价的表示可保留。新工作须用新 Task ID，不得挪用旧完成记录。
        """
        if type(plan) is not LocalPlan:
            _reject("INVALID_PLAN", "必须显式提供 LocalPlan")
        def apply(state):
            if any(_live(lease, now) for lease in state["leases"].values()) or _verification_agents(state, now):
                _reject("PLAN_IN_USE", "存在活跃租约或验收预留时不得替换计划/Agent 档案")
            if plan.version != expected_version + 1:
                _reject("PLAN_VERSION", "新版本必须恰好递增 1")
            canonical = _canonical_plan(plan)
            previous = state["plan"]["tasks"]
            if not previous.keys() <= canonical["tasks"].keys():
                _reject("TASK_REMOVAL", "本原型不删除任务，避免复用身份或丢失世代历史")
            if any(task["status"] == "DONE" and canonical["tasks"][task_id]["status"] != "DONE"
                   for task_id, task in previous.items()):
                _reject("DONE_REGRESSION", "已完成的本地依赖不得退回未完成状态")
            for task_id, task in previous.items():
                if task["status"] == "DONE" and canonical["tasks"][task_id] != task:
                    _reject("DONE_DEFINITION_CHANGED",
                            f"已完成任务 {task_id} 的执行定义或依赖不可更改；新工作须使用新 Task ID")
            state["plan"] = canonical
            return canonical
        return self._transaction(project_id=plan.project_id, plan_id=plan.plan_id,
                                 plan_version=expected_version, request_id=request_id,
                                 now=now, kind="REPLACE_PLAN", apply=apply)
