"""离线控制器组合原型：只接注入的 fake executor/clock/store，不导入真实 Runner。

复用 scheduling 的 PLANNED 匹配、LocalLeaseStore 的原子 claim、execution_policy
的显式绑定判断。平台拒绝在本地运行账本中单调保留，并阻断该任务换 run ID 重试。
验证由另一个显式 VERIFIER 绑定和独立回调模拟；完成记录与本地 DONE 同事务提交。

所有对象/会话名/验证引用均依赖调用方提供的可信来源，不是 Python 身份认证。
回调必须是离线 fake：本模块无法阻止任意 Python 回调执行真实副作用，所以不得
接入真实执行器。沙箱、实际工具效果、可信身份、运行时隔离均未完成；动作准备与
回调之间不具有真实执行原子性。IN_FLIGHT 崩溃不自动重跑，COMMIT_UNCERTAIN
不重试。失败记录不释放原租约，防止失败后静默换执行者；过期由原型 store 判断。
run 的调用占用持久登记，重复调用只读返回 IN_FLIGHT/VERIFYING，不接管崩溃运行。
验收资源与任务租约共用锁内互斥：成功完成时释放，失败/崩溃保留到绑定到期。
这些预留不是实际运行时 fencing，不能停止已过期的任意 Python 回调。
Super 的派发意图由可信编排调用在原子 claim 中显式固定；后续 DENY 只按该历史意图
归因，与当前执行资格/到期分离，不借 ALLOW 副本重新授权，不采信 run 阶段的新目标。
意图缺失的历史记录不自动补认；收到拒绝时阻断 store，等待离线审查。
这里的不可变性仅约束本原型事务接口，不抵御任意 Python 回调或盘上状态的恶意改写。
持久 denied_tasks 是跨 run 的拒绝权威；写入拒绝时同事务归并受影响的未完成 run。
任务自身或依赖链被拒绝后不得继续执行/完成；已合法提交的 DONE/lease/验证引用保持
历史原样，后续调用仍按拒绝返回，不借历史成功重跑。归并不释放或重派已有资源。
明确平台 DENY 必须在 run/handle 历史绑定校验后、既有继承拒绝的提前返回前持久归因；
继承拒绝不等于本 run 已收到明确拒绝，不能据此遗漏其不可变派发意图。
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import secrets
from enum import Enum
import math
from typing import Protocol

from AgentOS.coop import scheduling
from AgentOS.coop.local_leases import (
    LeaseHandle, LeaseRejected, StoreCommitUncertain, _verification_agents as _reserved_agents,
    _denial_blocks, _dependencies_ready,
)
from AgentOS.governance.authority import execution_policy as policy


BOUNDARY = "离线模拟：沙箱、实际工具效果、可信身份、运行时隔离均未完成；不是生产控制器。"
TERMINAL = {"PLATFORM_DENIED", "POLICY_DENIED", "EXECUTION_FAILED", "VERIFICATION_FAILED",
            "BINDING_FAILED", "LEASE_FAILED", "DONE"}


class ControllerRejected(RuntimeError):
    pass


class _RunIdentityRejected(ControllerRejected):
    """run/handle 未对应持久认领记录；不进入拒绝归因或已有任务的故障记账。"""


class PlatformRefused(RuntimeError):
    """离线 fake 显式报告平台拒绝；不按普通执行异常降级。"""


class RunStatus(Enum):
    IN_FLIGHT = "IN_FLIGHT"
    VERIFYING = "VERIFYING"
    DONE = "DONE"
    PLATFORM_DENIED = "PLATFORM_DENIED"
    POLICY_DENIED = "POLICY_DENIED"
    EXECUTION_FAILED = "EXECUTION_FAILED"
    VERIFICATION_FAILED = "VERIFICATION_FAILED"
    BINDING_FAILED = "BINDING_FAILED"
    LEASE_FAILED = "LEASE_FAILED"
    STORE_FAILED = "STORE_FAILED"
    COMMIT_UNCERTAIN = "COMMIT_UNCERTAIN"


@dataclass(frozen=True)
class RunResult:
    status: RunStatus
    code: str
    run_id: str
    boundary: str = BOUNDARY

    def __bool__(self):
        raise TypeError("RunResult 须显式检查 status，不能当作执行成功布尔值")


@dataclass(frozen=True)
class TrustedCall:
    """调用方提供的绑定与平台快照；类型不证明可信来源，不从模型/头/环境推断。"""

    binding: policy.ExecutionBinding
    controller: policy.ControllerSnapshot


@dataclass(frozen=True)
class FakeExecutionReport:
    succeeded: bool
    platform_verdict: policy.PlatformVerdict


@dataclass(frozen=True)
class VerificationReport:
    passed: bool
    platform_verdict: policy.PlatformVerdict
    project_id: str
    plan_id: str
    plan_version: int
    task_id: str
    lease_generation: int
    run_id: str
    verifier_session_id: str
    evidence_ref: str


class InjectedStore(Protocol):
    def snapshot(self) -> dict: ...
    def acquire(self, **kwargs) -> LeaseHandle: ...
    def complete(self, handle, **kwargs) -> LeaseHandle: ...
    def _controller_update(self, **kwargs): ...
    def _controller_block(self): ...


def _id(value):
    if not isinstance(value, str) or not value or len(value) > 64 or value != value.strip():
        raise ControllerRejected("标识须为 1..64 字符的非空字符串")
    return value


def _ledger(state):
    return state.setdefault("controller", {"runs": {}, "denied_tasks": []})


def _run_record(state, run_id, handle):
    record = _ledger(state)["runs"].get(run_id)
    if (record is None or (record["task_id"], record["lease_id"], record["generation"])
            != (handle.task_id, handle.lease_id, handle.generation)):
        raise _RunIdentityRejected("run ID 与租约绑定不一致")
    if (type(handle.execution_role) is not policy.ExecutionRole or type(handle.owned_files) is not tuple
            or type(handle.plan_version) is not int or type(handle.generation) is not int
            or type(handle.expires_at) not in (int, float)):
        raise _RunIdentityRejected("CLAIM_INTENT_BINDING_MISMATCH")
    intent = record.get("claim_intent")
    if intent is not None:
        expected = {"project_id": handle.project_id, "plan_id": handle.plan_id, "plan_version": handle.plan_version,
                    "task_id": handle.task_id, "agent_id": handle.agent_id, "lease_id": handle.lease_id,
                    "generation": handle.generation, "expires_at": handle.expires_at,
                    "execution_role": handle.execution_role.value, "owned_files": list(handle.owned_files)}
        if any(intent.get(key) != value for key, value in expected.items()):
            raise _RunIdentityRejected("CLAIM_INTENT_BINDING_MISMATCH")
    else:
        # 旧记录没有意图时，至少须对应完整的持久 lease；不把三个相同字段当身份。
        lease = state["leases"].get(handle.lease_id)
        expected = {"project_id": handle.project_id, "plan_id": handle.plan_id, "plan_version": handle.plan_version,
                    "task_id": handle.task_id, "agent_id": handle.agent_id, "lease_id": handle.lease_id,
                    "generation": handle.generation, "expires_at": handle.expires_at,
                    "execution_role": handle.execution_role.value, "owned_files": list(handle.owned_files)}
        if lease is None or any(lease.get(key) != value for key, value in expected.items()):
            raise _RunIdentityRejected("CLAIM_INTENT_BINDING_MISMATCH")
    return record


def _lease_row(state, handle, now):
    plan = state["plan"]
    expected = (handle.project_id, handle.plan_id, handle.plan_version)
    if (plan["project_id"], plan["plan_id"], plan["version"]) != expected:
        raise ControllerRejected("LEASE_PLAN_MISMATCH")
    row = state["leases"].get(handle.lease_id)
    if (row is None or row["status"] != "ACTIVE" or row["expires_at"] <= now
            or state["generations"].get(handle.task_id) != handle.generation
            or (row["task_id"], row["agent_id"], row["generation"], row["expires_at"], row["execution_role"], tuple(row["owned_files"]))
            != (handle.task_id, handle.agent_id, handle.generation, handle.expires_at, handle.execution_role.value, handle.owned_files)):
        raise ControllerRejected("LEASE_STALE_OR_EXPIRED")
    task = plan["tasks"][handle.task_id]
    if task["status"] != "OPEN" or not _dependencies_ready(state, handle.task_id):
        raise ControllerRejected("DEPENDENCY_OR_TASK_CHANGED")


class _ExistingRun(Exception):
    """锁内只读返回：抛出以避免提交请求账本或改变原调用状态。"""

    def __init__(self, result):
        self.result = result


def _task_denied(state, record):
    return record["platform_denied"] or _denial_blocks(state, record["task_id"])


def _reconcile_denied_runs(state):
    """拒绝账本与受影响的未完成 run 同事务归并；不改写历史 DONE 证据。

    保留原 lease、意图、步骤和验收预留，不释放资源、不接管回调、不传播新派发意图。
    即使旧终态曾误记为普通失败，也以持久任务拒绝为准修正状态及 code。
    """
    for record in _ledger(state)["runs"].values():
        if _task_denied(state, record) and record["status"] != "DONE":
            record["platform_denied"] = True
            record["status"], record["code"] = "PLATFORM_DENIED", "PLATFORM_DENIED"


def _denial_needs_reconciliation(state):
    return any(_task_denied(state, record) and record["status"] != "DONE"
               and (record["platform_denied"] is not True or record["status"] != "PLATFORM_DENIED"
                    or record["code"] != "PLATFORM_DENIED")
               for record in _ledger(state)["runs"].values())


def _existing_result(state, record, run_id):
    if _task_denied(state, record):
        return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
    if record["status"] in TERMINAL:
        return RunResult(RunStatus(record["status"]), record["code"], run_id)
    status = RunStatus.VERIFYING if record["status"] == "VERIFYING" else RunStatus.IN_FLIGHT
    return RunResult(status, "RUN_ALREADY_IN_PROGRESS", run_id)


def _claim_intent(state, handle, dispatch_targets):
    """可信编排调用在 claim 事务中提交的意图，不接受 run 阶段补认。

    调用方必须保护该入口及输入来源；tuple/DispatchTarget 不是身份认证。
    空意图明确表示不派发，不能从后续 caller.scope 自动扩大。
    """
    if type(dispatch_targets) is not tuple:
        raise ControllerRejected("CLAIM_INTENT_INVALID")
    if dispatch_targets and handle.execution_role is not policy.ExecutionRole.SUPER:
        raise ControllerRejected("CLAIM_INTENT_ROLE_DENIED")
    targets = {}
    for target in dispatch_targets:
        if (type(target) is not policy.DispatchTarget or type(target.role) is not policy.ExecutionRole
                or target.project_id != handle.project_id or not isinstance(target.task_id, str)
                or target.task_id == handle.task_id or target.role is policy.ExecutionRole.SUPER):
            raise ControllerRejected("CLAIM_INTENT_TARGET_INVALID")
        task = state["plan"]["tasks"].get(target.task_id)
        if task is None or task["execution_role"] != target.role.value:
            raise ControllerRejected("CLAIM_INTENT_TARGET_MISMATCH")
        targets[target.task_id] = {"project_id": target.project_id, "task_id": target.task_id, "role": target.role.value}
    return {"project_id": handle.project_id, "plan_id": handle.plan_id, "plan_version": handle.plan_version,
            "task_id": handle.task_id, "agent_id": handle.agent_id, "lease_id": handle.lease_id,
            "generation": handle.generation, "expires_at": handle.expires_at,
            "execution_role": handle.execution_role.value, "owned_files": list(handle.owned_files),
            "dispatch_targets": [targets[key] for key in sorted(targets)]}


def _claimed_targets(record):
    # 仅使用持久意图，不根据当前时间、计划或 run 参数重新推断授权。
    intent = record.get("claim_intent")
    return None if intent is None else {target["task_id"] for target in intent["dispatch_targets"]}


def _call_matches(call, handle):
    if (type(call) is not TrustedCall or type(call.binding) is not policy.ExecutionBinding
            or type(call.binding.scope) is not policy.ExecutionScope):
        return False
    binding = call.binding
    if binding.session_id != handle.agent_id:
        return False  # 本原型显式约定会话标识与计划 Agent 标识相同，不猜测身份映射。
    return (binding.project_id, binding.plan_id, binding.plan_version, binding.task_id,
            binding.lease_generation, binding.expires_at, binding.role, binding.scope.write_paths) == (
                handle.project_id, handle.plan_id, handle.plan_version, handle.task_id,
                handle.generation, handle.expires_at, handle.execution_role, handle.owned_files)


class OfflineController:
    def __init__(self, *, store: InjectedStore, clock, executor, verifier):
        if executor is verifier:
            raise ControllerRejected("执行和独立验证不能是同一回调")
        self.store, self.clock = store, clock
        self.executor, self.verifier = executor, verifier
        self._task_denials = set()  # 持久化拒绝失败时，本实例也不能继续该任务。
        self._blocked_tasks = set()
        self._clock_floor = -math.inf

    def _now(self):
        now = self.clock()
        if type(now) not in (int, float) or not math.isfinite(now) or now < self._clock_floor:
            raise ControllerRejected("注入时钟必须返回有限且不倒退的时间")
        self._clock_floor = now
        return now

    def _quarantine(self, handle):
        self._blocked_tasks.add(handle.task_id)
        try:
            self.store._controller_block()
        except Exception:
            pass  # 原失败仍保留；不能以隔离失败触发真实执行或自动重试。

    def schedule(self) -> dict:
        """从注入 store 快照生成 PLANNED；不产生 claim 或运行成功结论。"""
        state, now = self.store.snapshot(), self._now()
        if any(record.get("platform_denied") and record.get("claim_intent") is None
               for record in state.get("controller", {}).get("runs", {}).values()):
            # 旧版已记录的拒绝同样不能靠重启/换子任务绕过；不从当前调用补认意图。
            self.store._controller_block()
            raise ControllerRejected("DENIAL_INTENT_MISSING")
        plan = state["plan"]
        active = [row for row in state["leases"].values() if row["status"] == "ACTIVE" and row["expires_at"] > now]
        reserved = _reserved_agents(state, now)
        denied = set(state.get("controller", {}).get("denied_tasks", ())) | self._task_denials | self._blocked_tasks
        rows = copy.deepcopy(list(plan["tasks"].values()))
        for row in rows:
            if (row["task_id"] in denied or not _dependencies_ready(state, row["task_id"])
                    or any(lease["task_id"] == row["task_id"] for lease in active)):
                row["status"] = "BLOCKED"
        # LocalAgent 标识不要求 AGOS 编号；仅作 scheduler 格式投影，绝非身份映射认证。
        aliases = {aid: f"AGOS-AGT-{index:04d}" for index, aid in enumerate(sorted(plan["agents"]), 1)}
        originals = {alias: aid for aid, alias in aliases.items()}
        # 现有 scheduler 只理解工程职责；显式分执行角色匹配池，绝不用模型名替代。
        assignments, blocked = [], []
        for role in policy.ExecutionRole:
            role_rows = copy.deepcopy(rows)
            for row in role_rows:
                if row["execution_role"] != role.value and row["status"] != "DONE":
                    row["status"] = "BLOCKED"
            profiles = [{"agent_id": aliases[aid], **agent,
                         "status": "BUSY" if aid in reserved or any(lease["agent_id"] == aid for lease in active) else agent["status"]}
                        for aid, agent in plan["agents"].items() if agent["execution_role"] == role.value]
            view = scheduling.plan_ready_tasks(task_rows=role_rows, available_agents=profiles,
                                               active_workspaces=[{"status": "ACTIVE", "owned_files": row["owned_files"]} for row in active])
            # 跨执行角色的文件冲突由最终 claim 锁内再次裁决，不将排期当成租约。
            assignments.extend({**row, "agent_id": originals[row["agent_id"]]} for row in view["assignments"])
            blocked.extend(row for row in view["blocked"] if plan["tasks"][row["task_id"]]["execution_role"] == role.value)
        return {"status": "PLANNED", "project_id": plan["project_id"], "plan_id": plan["plan_id"],
                "plan_version": plan["version"], "assignments": assignments, "blocked": blocked}

    def claim(self, *, run_id, project_id, plan_id, plan_version, task_id, agent_id,
              expected_generation, ttl_seconds, dispatch_targets: tuple[policy.DispatchTarget, ...] | None = None) -> LeaseHandle:
        """可信编排入口：Super 须显式给出本 run 的派发意图（可为空）。

        意图与 lease 同事务固定，只用于范围上限与拒绝归因，不授予当前执行资格。
        不得把未验证的用户 payload 直接转交给此入口。
        """
        _id(run_id)
        if task_id in self._task_denials:
            raise ControllerRejected("PLATFORM_DENIED")
        if task_id in self._blocked_tasks:
            raise ControllerRejected("TASK_QUARANTINED")
        view = self.schedule()
        if (view["project_id"], view["plan_id"], view["plan_version"]) != (project_id, plan_id, plan_version):
            raise ControllerRejected("PLAN_MISMATCH")
        if not any((row["task_id"], row["agent_id"]) == (task_id, agent_id) for row in view["assignments"]):
            raise ControllerRejected("NOT_PLANNED")

        def attach(state, handle):
            ledger = _ledger(state)
            if task_id in ledger["denied_tasks"] or run_id in ledger["runs"]:
                raise ControllerRejected("任务已拒绝或 run ID 已使用")
            if any(record.get("platform_denied") and record.get("claim_intent") is None
                   for record in ledger["runs"].values()):
                raise ControllerRejected("DENIAL_INTENT_MISSING")
            if dispatch_targets is None and handle.execution_role is policy.ExecutionRole.SUPER:
                raise ControllerRejected("CLAIM_INTENT_REQUIRED")
            intent = _claim_intent(state, handle, () if dispatch_targets is None else dispatch_targets)
            ledger["runs"][run_id] = {"claim_intent": intent, "task_id": task_id, "lease_id": handle.lease_id,
                                      "generation": handle.generation, "status": "CLAIMED", "next_step": 0,
                                      "platform_denied": False, "verification": None, "code": "CLAIMED",
                                      "dispatch_targets": []}
        return self.store.acquire(project_id=project_id, plan_id=plan_id, plan_version=plan_version,
                                  task_id=task_id, agent_id=agent_id, expected_generation=expected_generation,
                                  request_id=f"ctl:{run_id}:claim", now=self._now(), ttl_seconds=ttl_seconds,
                                  _transition=attach)

    def _record(self, run_id, handle, *, stage, status, code, denial=False):
        if denial:
            self._task_denials.add(handle.task_id)
        unattributed = False

        def apply(state):
            nonlocal unattributed
            ledger = _ledger(state)
            record = _run_record(state, run_id, handle)
            if denial:
                targets = _claimed_targets(record)
                unattributed = targets is None
                blocked = {handle.task_id, *(targets or ())}
                if record["status"] != "DONE":
                    record["dispatch_targets"] = sorted(targets or ())
                ledger["denied_tasks"] = sorted(set(ledger["denied_tasks"]) | blocked)
                self._task_denials.update(blocked)
            _reconcile_denied_runs(state)
            if _task_denied(state, record):
                self._task_denials.add(handle.task_id)
                return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
            if record["status"] not in TERMINAL:
                record["status"], record["code"] = status, code
            return RunResult(RunStatus(record["status"]), record["code"], run_id)
        # 失败/拒绝记录使用最近已验证的注入时间，时钟随后失败不能覆盖已观察到的拒绝。
        try:
            now = max(self._clock_floor, self.store.snapshot()["last_now"])
            result = self.store._controller_update(request_id=f"ctl:{run_id}:{stage}", now=now, apply=apply)
            if denial and unattributed:
                # 历史缺失意图：不得从当前 payload 补认，也不能让重启洗掉未知归因。
                self._quarantine(handle)
            return result
        except Exception:
            if denial:
                self._quarantine(handle)
            raise

    def _persistent_denial_result(self, run_id, handle):
        """故障返回也优先查询持久拒绝；只归并账本，不重试任何执行或完成操作。"""
        try:
            state = self.store.snapshot()
            record = _run_record(state, run_id, handle)
            if not _task_denied(state, record):
                return None
            self._task_denials.add(handle.task_id)
            if _denial_needs_reconciliation(state):
                return self._record(run_id, handle, stage=f"reconcile-denial:{secrets.token_hex(8)}",
                                    status="PLATFORM_DENIED", code="PLATFORM_DENIED")
            return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
        except Exception:
            return None  # 无法读取时不猜测盘上状态，由原故障分支保守隔离。

    def _prepare(self, run_id, handle, *, step, call, action):
        # 平台拒绝优先于绑定或时钟错误，不允许用格式错误掩盖真实拒绝。
        if (type(call) is TrustedCall and type(call.controller) is policy.ControllerSnapshot
                and call.controller.platform_verdict is policy.PlatformVerdict.DENY):
            return self._record(run_id, handle, stage=f"deny-{step}", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
        if handle.task_id in self._task_denials:
            return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
        if not _call_matches(call, handle):
            return self._record(run_id, handle, stage=f"binding-{step}", status="BINDING_FAILED", code="BINDING_MISMATCH")
        now = self._now()
        decision = policy.evaluate(action, binding=call.binding, controller=call.controller, now=now)
        if decision.eligible is not True:
            return self._record(run_id, handle, stage=f"policy-{step}", status="POLICY_DENIED", code=decision.code)

        def prepare(state):
            ledger = _ledger(state)
            record = _run_record(state, run_id, handle)
            _reconcile_denied_runs(state)
            if _task_denied(state, record):
                return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
            _lease_row(state, handle, now)
            if (record["lease_id"], record["generation"], record["status"], record["next_step"]) != (
                    handle.lease_id, handle.generation, "CLAIMED", step):
                raise ControllerRejected("运行已终结、动作正在执行或步骤重放")
            if action.action is policy.Action.DISPATCH:
                intent = record.get("claim_intent")
                requested = {"project_id": action.target.project_id, "task_id": action.target.task_id,
                             "role": action.target.role.value}
                if intent is None or requested not in intent["dispatch_targets"]:
                    raise ControllerRejected("DISPATCH_NOT_CLAIMED")
                target = state["plan"]["tasks"].get(action.target.task_id)
                if (target is None or target["status"] != "OPEN" or target["execution_role"] != action.target.role.value
                        or not _dependencies_ready(state, action.target.task_id)):
                    raise ControllerRejected("DISPATCH_TARGET_NOT_READY")
                if action.target.task_id in ledger["denied_tasks"]:
                    raise ControllerRejected("DISPATCH_TARGET_PLATFORM_DENIED")
                record["dispatch_targets"].append(action.target.task_id)
            record["status"] = "IN_FLIGHT"
            return None
        return self.store._controller_update(request_id=f"ctl:{run_id}:prepare-{step}", now=now, apply=prepare)

    def run(self, *, run_id, handle: LeaseHandle, actions: tuple[policy.Operation, ...],
            caller: TrustedCall, verification: TrustedCall) -> RunResult:
        """只执行注入 fake；失败不降级、不递归重试、不自动释放/重派。"""
        _id(run_id)
        if type(handle) is not LeaseHandle:
            raise ControllerRejected("必须使用已 claim 的精确租约句柄")
        ownership = {"acquired": False}
        try:
            return self._run(run_id, handle, actions, caller, verification, ownership)
        except _ExistingRun as existing:
            return existing.result
        except _RunIdentityRejected as exc:
            # 未识别的 run/handle 不能触发归因、污染内存拒绝或隔离另一个合法 store。
            return RunResult(RunStatus.LEASE_FAILED, str(exc), run_id)
        except StoreCommitUncertain:
            self._quarantine(handle)
            status = RunStatus.PLATFORM_DENIED if handle.task_id in self._task_denials else RunStatus.COMMIT_UNCERTAIN
            return RunResult(status, "COMMIT_UNCERTAIN", run_id)
        except (LeaseRejected, ControllerRejected) as exc:
            denied = self._persistent_denial_result(run_id, handle)
            if denied is not None:
                return denied
            if handle.task_id in self._task_denials:
                self._quarantine(handle)
                return RunResult(RunStatus.PLATFORM_DENIED, "DENIAL_RECORD_UNCONFIRMED", run_id)
            if not ownership["acquired"]:
                return RunResult(RunStatus.LEASE_FAILED, str(exc), run_id)
            try:
                return self._record(run_id, handle, stage="lease-failure", status="LEASE_FAILED", code=str(exc))
            except StoreCommitUncertain:
                self._quarantine(handle)
                status = RunStatus.PLATFORM_DENIED if handle.task_id in self._task_denials else RunStatus.COMMIT_UNCERTAIN
                return RunResult(status, "COMMIT_UNCERTAIN", run_id)
            except Exception:
                denied = self._persistent_denial_result(run_id, handle)
                self._quarantine(handle)
                if denied is not None:
                    return denied
                status = RunStatus.PLATFORM_DENIED if handle.task_id in self._task_denials else RunStatus.STORE_FAILED
                return RunResult(status, "FAILURE_RECORD_UNCONFIRMED", run_id)
        except OSError:
            denied = self._persistent_denial_result(run_id, handle)
            self._quarantine(handle)
            if denied is not None:
                return denied
            status = RunStatus.PLATFORM_DENIED if handle.task_id in self._task_denials else RunStatus.STORE_FAILED
            return RunResult(status, "STORE_FAILED", run_id)
        except Exception:
            denied = self._persistent_denial_result(run_id, handle)
            self._quarantine(handle)
            if denied is not None:
                return denied
            status = RunStatus.PLATFORM_DENIED if handle.task_id in self._task_denials else RunStatus.STORE_FAILED
            return RunResult(status, "CONTROLLER_FAILED", run_id)

    def _run(self, run_id, handle, actions, caller, verification, ownership):
        state = self.store.snapshot()
        record = _run_record(state, run_id, handle)
        # 先确认 run/handle 的历史绑定，再处理明确 DENY，最后才允许既有拒绝提前返回。
        # 继承拒绝仅说明本 run 不能执行，并不代表其自身及派发意图已经明确归因。
        if any(type(call) is TrustedCall and type(call.controller) is policy.ControllerSnapshot
               and call.controller.platform_verdict is policy.PlatformVerdict.DENY for call in (caller, verification)):
            # 仅读不可变 claim 意图；不检查当前资格，也不采信本次 action/scope 的新目标。
            return self._record(run_id, handle, stage=f"entry-denied:{secrets.token_hex(8)}", status="PLATFORM_DENIED",
                                code="PLATFORM_DENIED", denial=True)
        if _task_denied(state, record) or handle.task_id in self._task_denials:
            if record.get("claim_intent") is None:
                self._quarantine(handle)
            elif _denial_needs_reconciliation(state):
                return self._record(run_id, handle, stage=f"reconcile-denial:{secrets.token_hex(8)}",
                                    status="PLATFORM_DENIED", code="PLATFORM_DENIED")
            return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
        if record["status"] in TERMINAL:
            return RunResult(RunStatus(record["status"]), record["code"], run_id)
        if record["status"] in ("IN_FLIGHT", "VERIFYING") or record.get("invocation"):
            return _existing_result(state, record, run_id)

        def enter(state):
            record = _run_record(state, run_id, handle)
            if _task_denied(state, record):
                _reconcile_denied_runs(state)
                return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
            if (record["status"] in TERMINAL
                    or record["status"] in ("IN_FLIGHT", "VERIFYING") or record.get("invocation")):
                raise _ExistingRun(_existing_result(state, record, run_id))
            record["invocation"] = invocation

        # 独立控制器也竞争同一 store 事务；占用覆盖 CLAIMED 的动作间隙及验收阶段。
        # 进程崩溃留下的占用只返回进行中，不自动接管、执行或降为失败。
        invocation = secrets.token_hex(16)
        entered = self.store._controller_update(request_id=f"ctl:{run_id}:enter:{invocation}", now=self._now(), apply=enter)
        if entered is not None:
            return entered
        ownership["acquired"] = True
        if handle.task_id in self._blocked_tasks:
            raise ControllerRejected("TASK_QUARANTINED")
        if type(actions) is not tuple or not actions:
            raise ControllerRejected("actions 必须是非空固定动作元组，不能空执行后宣称完成")
        for step, action in enumerate(actions):
            prepared = self._prepare(run_id, handle, step=step, call=caller, action=action)
            if prepared is not None:
                return prepared
            try:
                report = self.executor(action)  # 只应注入离线 fake。
            except PlatformRefused:
                return self._record(run_id, handle, stage=f"executor-deny-{step}", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
            except Exception:
                return self._record(run_id, handle, stage=f"executor-error-{step}", status="EXECUTION_FAILED", code="EXECUTOR_EXCEPTION")
            if type(report) is FakeExecutionReport and report.platform_verdict is policy.PlatformVerdict.DENY:
                return self._record(run_id, handle, stage=f"executor-deny-{step}", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
            if (type(report) is not FakeExecutionReport or report.succeeded is not True
                    or report.platform_verdict is not policy.PlatformVerdict.ALLOW):
                return self._record(run_id, handle, stage=f"executor-failed-{step}", status="EXECUTION_FAILED", code="EXECUTION_NOT_CONFIRMED")

            def accept(state):
                record = _run_record(state, run_id, handle)
                _reconcile_denied_runs(state)
                if _task_denied(state, record):
                    return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
                _lease_row(state, handle, self._now())
                if record["status"] != "IN_FLIGHT" or record["next_step"] != step:
                    raise ControllerRejected("动作结果与当前步骤不匹配")
                record["status"], record["next_step"] = "CLAIMED", step + 1
                return None
            result = self.store._controller_update(request_id=f"ctl:{run_id}:accept-{step}", now=self._now(), apply=accept)
            if result is not None:
                return result
        return self._verify_and_complete(run_id, handle, caller, verification, len(actions))

    def _verify_and_complete(self, run_id, handle, caller, verification, step):
        if (type(verification) is TrustedCall and type(verification.controller) is policy.ControllerSnapshot
                and verification.controller.platform_verdict is policy.PlatformVerdict.DENY):
            return self._record(run_id, handle, stage="verifier-denied", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
        if (type(verification) is not TrustedCall or type(verification.binding) is not policy.ExecutionBinding
                or type(caller) is not TrustedCall or type(caller.binding) is not policy.ExecutionBinding
                or verification.binding.role is not policy.ExecutionRole.VERIFIER
                or verification.binding.session_id == caller.binding.session_id):
            return self._record(run_id, handle, stage="verification-invalid", status="VERIFICATION_FAILED", code="VERIFIER_NOT_INDEPENDENT")
        verifier_binding = verification.binding
        if (verifier_binding.project_id, verifier_binding.plan_id, verifier_binding.plan_version,
                verifier_binding.task_id, verifier_binding.lease_generation, verifier_binding.expires_at) != (
                handle.project_id, handle.plan_id, handle.plan_version, handle.task_id, handle.generation, handle.expires_at):
            return self._record(run_id, handle, stage="verification-invalid", status="VERIFICATION_FAILED", code="VERIFIER_BINDING_MISMATCH")
        read = policy.Operation(handle.project_id, verifier_binding.session_id, handle.task_id, handle.plan_id,
                                handle.plan_version, handle.generation, policy.Action.READ)
        # 验证有单独的只读角色，而非复用执行者的 SUB 角色。
        decision = policy.evaluate(read, binding=verifier_binding, controller=verification.controller, now=self._now())
        if decision.eligible is not True:
            return self._record(run_id, handle, stage="verification-invalid", status="VERIFICATION_FAILED", code=decision.code)

        def prepare(state):
            ledger = _ledger(state)
            record = _run_record(state, run_id, handle)
            _reconcile_denied_runs(state)
            if _task_denied(state, record):
                return RunResult(RunStatus.PLATFORM_DENIED, "PLATFORM_DENIED", run_id)
            now = self._now()
            _lease_row(state, handle, now)
            verifier = state["plan"]["agents"].get(verifier_binding.session_id)
            if (verifier is None or verifier["execution_role"] != policy.ExecutionRole.VERIFIER.value
                    or verifier["role"] != "INDEPENDENT_VERIFIER" or verifier["status"] != "IDLE"
                    or verifier_binding.session_id == handle.agent_id
                    or verifier_binding.scope.write_paths or verifier_binding.scope.dispatch_targets):
                raise ControllerRejected("VERIFIER_NOT_INDEPENDENT")
            if (any(row["agent_id"] == verifier_binding.session_id and row["status"] == "ACTIVE"
                    and row["expires_at"] > now for row in state["leases"].values())
                    or verifier_binding.session_id in _reserved_agents(state, now)):
                raise ControllerRejected("VERIFIER_RESOURCE_BUSY")
            if record["status"] != "CLAIMED" or record["next_step"] != step:
                raise ControllerRejected("不能重放验证或接管未完成动作")
            record["verification_reservation"] = {"agent_id": verifier_binding.session_id,
                                                    "expires_at": verifier_binding.expires_at,
                                                    "status": "ACTIVE"}
            record["status"] = "VERIFYING"
            return None
        result = self.store._controller_update(request_id=f"ctl:{run_id}:verify-prepare", now=self._now(), apply=prepare)
        if result is not None:
            return result
        try:
            report = self.verifier(handle, run_id, verifier_binding)
        except PlatformRefused:
            return self._record(run_id, handle, stage="verification-denied", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
        except Exception:
            return self._record(run_id, handle, stage="verification-error", status="VERIFICATION_FAILED", code="VERIFIER_EXCEPTION")
        if type(report) is VerificationReport and report.platform_verdict is policy.PlatformVerdict.DENY:
            return self._record(run_id, handle, stage="verification-denied", status="PLATFORM_DENIED", code="PLATFORM_DENIED", denial=True)
        if (type(report) is not VerificationReport or report.passed is not True
                or report.platform_verdict is not policy.PlatformVerdict.ALLOW
                or not isinstance(report.evidence_ref, str) or not report.evidence_ref.strip()
                or (report.project_id, report.plan_id, report.plan_version, report.task_id, report.lease_generation,
                    report.run_id, report.verifier_session_id) != (handle.project_id, handle.plan_id, handle.plan_version,
                    handle.task_id, handle.generation, run_id, verifier_binding.session_id)):
            return self._record(run_id, handle, stage="verification-failed", status="VERIFICATION_FAILED", code="VERIFICATION_NOT_CONFIRMED")

        def finish(state, completed):
            ledger = _ledger(state)
            record = _run_record(state, run_id, handle)
            if _task_denied(state, record):
                raise ControllerRejected("PLATFORM_DENIED")
            if not _dependencies_ready(state, handle.task_id):
                raise ControllerRejected("DEPENDENCY_OR_TASK_CHANGED")
            if record["status"] != "VERIFYING" or record["lease_id"] != completed.lease_id:
                raise ControllerRejected("验证与完成租约不匹配")
            now = self._now()
            reservation = record.get("verification_reservation")
            if (reservation != {"agent_id": verifier_binding.session_id,
                                "expires_at": verifier_binding.expires_at, "status": "ACTIVE"}
                    or now >= verifier_binding.expires_at):
                raise ControllerRejected("VERIFIER_RESERVATION_EXPIRED_OR_CHANGED")
            if any(row["agent_id"] == verifier_binding.session_id and row["status"] == "ACTIVE"
                   and row["expires_at"] > now for row in state["leases"].values()):
                raise ControllerRejected("VERIFIER_RESOURCE_BUSY")
            reservation["status"] = "RELEASED"
            record["verification"] = {"evidence_ref": report.evidence_ref, "verifier_session_id": report.verifier_session_id,
                                       "project_id": report.project_id, "plan_id": report.plan_id,
                                       "task_id": report.task_id, "run_id": report.run_id, "lease_id": completed.lease_id,
                                       "plan_version": report.plan_version, "generation": report.lease_generation}
            record["status"], record["code"] = "DONE", "SIMULATION_VERIFIED"
        self.store.complete(handle, request_id=f"ctl:{run_id}:complete", now=self._now(), _transition=finish)
        return RunResult(RunStatus.DONE, "SIMULATION_VERIFIED", run_id)
