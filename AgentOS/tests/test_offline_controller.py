"""离线组合测试：注入 fake 执行器/时钟/store 代理，仅访问 tmp_path 状态。

不调用模型、进程、网络、业务工具或生产数据库。独立验证只是一项离线模拟契约。
"""
from __future__ import annotations

from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import replace
from pathlib import Path
from threading import Barrier, Event
import sys

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from AgentOS.coop import offline_controller as ctl
from AgentOS.coop import local_leases as leases
from AgentOS.governance.authority import execution_policy as p


A, B, SUPER = "AGOS-TSK-0001", "AGOS-TSK-0002", "AGOS-TSK-0003"


class FakeClock:
    def __init__(self):
        self.value = 10.0
        self.error = None

    def __call__(self):
        if self.error:
            raise self.error
        return self.value


class FakeStore:
    """注入代理：真实原子引擎只落临时目录，竞态/故障用回调注入而非真实进程。"""
    def __init__(self, backing):
        self.backing = backing
        self.before_acquire = None
        self.before_update = None
        self.fail_update = None
        self.fail_complete = None
        self.before_complete = None
        self.reject_completed_transition = False
        self.calls = []

    def snapshot(self):
        return self.backing.snapshot()

    def acquire(self, **kwargs):
        self.calls.append("acquire")
        if self.before_acquire:
            self.before_acquire()
        return self.backing.acquire(**kwargs)

    def complete(self, handle, **kwargs):
        self.calls.append("complete")
        if self.before_complete:
            self.before_complete(handle)
        if self.fail_complete:
            raise self.fail_complete
        if self.reject_completed_transition:
            original = kwargs["_transition"]
            def reject_after_receipt(state, completed):
                original(state, completed)
                raise ctl.ControllerRejected("fixture: completion receipt transaction rejected")
            kwargs["_transition"] = reject_after_receipt
        return self.backing.complete(handle, **kwargs)

    def _controller_update(self, **kwargs):
        if self.before_update:
            self.before_update(kwargs["request_id"])
        if self.fail_update and self.fail_update(kwargs["request_id"]):
            raise OSError("fixture: controller record failed")
        return self.backing._controller_update(**kwargs)

    def _controller_block(self):
        self.calls.append("quarantine")
        return self.backing._controller_block()


def plan():
    return leases.LocalPlan("project", "plan", 1, (
        leases.LocalTask(A, required_capabilities=("python",), owned_files=("src/a.py",)),
        leases.LocalTask(B, required_capabilities=("python",), owned_files=("src/b.py",), depends_on=(A,)),
        leases.LocalTask(SUPER, required_role="MISSION_OWNER", execution_role=p.ExecutionRole.SUPER),
    ), (
        leases.LocalAgent("worker", capabilities=("python",)),
        leases.LocalAgent("super", role="MISSION_OWNER", execution_role=p.ExecutionRole.SUPER),
        leases.LocalAgent("verifier", role="INDEPENDENT_VERIFIER", execution_role=p.ExecutionRole.VERIFIER),
    ))


class Harness:
    def __init__(self, tmp_path, local_plan=None):
        backing = leases.LocalLeaseStore(tmp_path / "controller-store")
        backing.initialize(plan() if local_plan is None else local_plan, now=0.0)
        self.store = FakeStore(backing)
        self.clock = FakeClock()
        self.effects, self.verifications = [], []
        self.execute_hook = self.verify_hook = None
        self.controller = self.fresh()

    def executor(self, operation):
        self.effects.append(operation)
        if self.execute_hook:
            return self.execute_hook(operation)
        return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)

    def verifier(self, handle, run_id, binding):
        self.verifications.append((handle, run_id, binding))
        report = ctl.VerificationReport(True, p.PlatformVerdict.ALLOW, handle.project_id, handle.plan_id,
                                        handle.plan_version, handle.task_id, handle.generation, run_id,
                                        binding.session_id, "fixture-evidence")
        return self.verify_hook(handle, report) if self.verify_hook else report

    def fresh(self):
        return ctl.OfflineController(store=self.store, clock=self.clock, executor=self.executor, verifier=self.verifier)

    def claim(self, task=A, run="run-a", agent="worker", **changes):
        # fixture 的可信编排入口在 claim 时固定意图，run 的 caller 不是意图来源。
        targets = (p.DispatchTarget("project", A, p.ExecutionRole.SUB),) if task == SUPER else ()
        args = dict(run_id=run, project_id="project", plan_id="plan", plan_version=1,
                    task_id=task, agent_id=agent, expected_generation=0, ttl_seconds=20.0,
                    dispatch_targets=targets)
        args.update(changes)
        return self.controller.claim(**args)

    def bindings(self, handle):
        scope = p.ExecutionScope(handle.owned_files,
                                  (p.DispatchTarget("project", A, p.ExecutionRole.SUB),)
                                  if handle.execution_role is p.ExecutionRole.SUPER else ())
        caller = p.ExecutionBinding("project", handle.agent_id, handle.task_id, "plan", handle.plan_version,
                                     handle.generation, handle.execution_role, scope, handle.expires_at)
        verifier = replace(caller, session_id="verifier", role=p.ExecutionRole.VERIFIER, scope=p.ExecutionScope())
        return (ctl.TrustedCall(caller, p.ControllerSnapshot(caller, p.PlatformVerdict.ALLOW)),
                ctl.TrustedCall(verifier, p.ControllerSnapshot(verifier, p.PlatformVerdict.ALLOW)))

    def action(self, handle, action=p.Action.WRITE, **changes):
        op = p.Operation("project", handle.agent_id, handle.task_id, "plan", handle.plan_version,
                         handle.generation, action, handle.owned_files if action is p.Action.WRITE else ())
        return replace(op, **changes)

    def run(self, handle, *, run_id="run-a", actions=None, caller=None, verification=None):
        default_caller, default_verifier = self.bindings(handle)
        return self.controller.run(run_id=run_id, handle=handle,
                                   actions=(self.action(handle),) if actions is None else actions,
                                   caller=default_caller if caller is None else caller,
                                   verification=default_verifier if verification is None else verification)


@pytest.fixture
def h(tmp_path):
    return Harness(tmp_path)


def test_schedule_claim_simulate_independent_verification_complete_and_release_dependency(h):
    view = h.controller.schedule()
    assert view["status"] == "PLANNED"
    assert (A, "worker") in {(row["task_id"], row["agent_id"]) for row in view["assignments"]}
    assert B not in {row["task_id"] for row in view["assignments"]}
    assert h.store.snapshot()["leases"] == {}
    handle = h.claim()
    assert h.store.snapshot()["controller"]["runs"]["run-a"]["status"] == "CLAIMED"
    result = h.run(handle)
    assert result.status is ctl.RunStatus.DONE
    assert result.code == "SIMULATION_VERIFIED"
    state = h.store.snapshot()
    assert state["plan"]["tasks"][A]["status"] == "DONE"
    record = state["controller"]["runs"]["run-a"]
    assert record["verification"]["lease_id"] == handle.lease_id
    assert record["verification"]["generation"] == handle.generation
    assert record["verification"]["verifier_session_id"] == "verifier"
    assert len(h.effects) == len(h.verifications) == 1
    assert (B, "worker") in {(row["task_id"], row["agent_id"]) for row in h.controller.schedule()["assignments"]}
    assert h.claim(B, run="run-b").task_id == B


def test_claim_is_not_completion_and_dependency_cannot_be_bypassed(h):
    h.claim()
    with pytest.raises(ctl.ControllerRejected, match="NOT_PLANNED"):
        h.claim(B, run="run-b")
    assert h.store.snapshot()["plan"]["tasks"][A]["status"] == "OPEN"
    assert h.effects == h.verifications == []


def test_plan_revision_between_schedule_and_claim_is_rechecked_atomically(h):
    h.store.before_acquire = lambda: h.store.backing.replace_plan(
        replace(plan(), version=2), expected_version=1, request_id="revision", now=10.0)
    with pytest.raises(leases.LeaseRejected, match="PLAN_MISMATCH"):
        h.claim()
    state = h.store.snapshot()
    assert state["leases"] == {}
    assert state.get("controller", {}).get("runs", {}) == {}
    assert h.effects == []


def test_atomic_claim_callback_rejection_does_not_leave_second_lease(h):
    first = h.claim()
    h.store.backing.release(first, request_id="release", now=10.0)
    before = h.store.snapshot()
    # 同一 run ID 重新 claim：成功请求重放或 run 记录检查都会在同一事务拒绝。
    with pytest.raises((leases.LeaseRejected, ctl.ControllerRejected)):
        h.claim(expected_generation=1)
    assert h.store.snapshot() == before


@pytest.mark.parametrize("paths", [("outside.py",), ("src/a.py", "outside.py")])
def test_out_of_scope_writes_never_reach_fake_executor(h, paths):
    handle = h.claim()
    result = h.run(handle, actions=(h.action(handle, paths=paths),))
    assert result.status is ctl.RunStatus.POLICY_DENIED
    assert h.effects == h.verifications == []
    assert h.store.snapshot()["plan"]["tasks"][A]["status"] == "OPEN"


def test_sub_recursive_dispatch_is_rejected_before_executor(h):
    handle = h.claim()
    caller, verifier = h.bindings(handle)
    recursive_scope = replace(caller.binding.scope, dispatch_targets=(p.DispatchTarget("project", B, p.ExecutionRole.SUB),))
    new_binding = replace(caller.binding, scope=recursive_scope)
    forged_permission = ctl.TrustedCall(new_binding, p.ControllerSnapshot(new_binding, p.PlatformVerdict.ALLOW))
    result = h.run(handle, caller=forged_permission, verification=verifier,
                   actions=(h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", B, p.ExecutionRole.SUB)),))
    assert result.status is ctl.RunStatus.POLICY_DENIED
    assert result.code == "DISPATCH_ROLE_DENIED"
    assert h.effects == h.verifications == []


def test_super_simulated_dispatch_is_authorized_but_does_not_claim_or_execute_child(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    result = h.run(handle, run_id="run-super", actions=(action,))
    assert result.status is ctl.RunStatus.DONE
    assert h.effects == [action]
    state = h.store.snapshot()
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    assert len(state["leases"]) == 1


@pytest.mark.parametrize("source", ["caller", "verifier", "executor", "executor-exception", "verifier-report"])
def test_platform_denial_is_terminal_persistent_and_never_overridden_by_later_success(h, source):
    handle = h.claim()
    caller, verifier = h.bindings(handle)
    if source in ("caller", "verifier"):
        target = caller if source == "caller" else verifier
        target = replace(target, controller=replace(target.controller, platform_verdict=p.PlatformVerdict.DENY))
        if source == "caller":
            caller = target
        else:
            verifier = target
    elif source == "executor":
        h.execute_hook = lambda _: ctl.FakeExecutionReport(True, p.PlatformVerdict.DENY)
    elif source == "executor-exception":
        def refuse(_):
            raise ctl.PlatformRefused("fixture refusal")
        h.execute_hook = refuse
    else:
        h.verify_hook = lambda _, report: replace(report, passed=True, platform_verdict=p.PlatformVerdict.DENY)
    result = h.run(handle, caller=caller, verification=verifier)
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    effect_count, verifier_count = len(h.effects), len(h.verifications)
    if source != "verifier-report":
        assert verifier_count == 0
    h.execute_hook = h.verify_hook = None
    h.controller = h.fresh()
    repeated = h.run(handle)
    assert repeated.status is ctl.RunStatus.PLATFORM_DENIED
    assert (len(h.effects), len(h.verifications)) == (effect_count, verifier_count)
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-a"]["status"] == "PLATFORM_DENIED"
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    h.clock.value = 31.0
    with pytest.raises(ctl.ControllerRejected):
        h.claim(run="new-run", expected_generation=1)


def test_executor_denial_survives_clock_failure_and_denial_record_io_failure(h):
    handle = h.claim()
    def refused(_):
        h.clock.error = RuntimeError("fixture clock unavailable")
        return ctl.FakeExecutionReport(True, p.PlatformVerdict.DENY)
    h.execute_hook = refused
    h.store.fail_update = lambda request: "executor-deny" in request
    result = h.run(handle)
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    assert "quarantine" in h.store.calls
    assert h.verifications == []
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        h.store.snapshot()


@pytest.mark.parametrize("fault", ["negative", "missing-evidence", "old-generation", "wrong-plan", "exception"])
def test_verification_failures_cannot_publish_done(h, fault):
    handle = h.claim()
    def verification_fault(_, report):
        if fault == "exception":
            raise RuntimeError("fixture verifier failure")
        changes = {"negative": {"passed": False}, "missing-evidence": {"evidence_ref": ""},
                   "old-generation": {"lease_generation": 999}, "wrong-plan": {"plan_version": 999}}
        return replace(report, **changes[fault])
    h.verify_hook = verification_fault
    result = h.run(handle)
    assert result.status is ctl.RunStatus.VERIFICATION_FAILED
    state = h.store.snapshot()
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    assert state["controller"]["runs"]["run-a"]["verification"] is None
    assert "complete" not in h.store.calls


def test_same_session_cannot_self_verify(h):
    handle = h.claim()
    caller, verifier = h.bindings(handle)
    binding = replace(verifier.binding, session_id=caller.binding.session_id)
    verifier = ctl.TrustedCall(binding, replace(verifier.controller, current_binding=binding))
    result = h.run(handle, verification=verifier)
    assert result.status is ctl.RunStatus.VERIFICATION_FAILED
    assert h.verifications == []


def test_expiry_after_execution_prevents_result_acceptance_and_verification(h):
    handle = h.claim()
    def late(_):
        h.clock.value = handle.expires_at
        return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)
    h.execute_hook = late
    result = h.run(handle)
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.verifications == []
    assert h.store.snapshot()["plan"]["tasks"][A]["status"] == "OPEN"


def test_generation_change_during_fake_execution_cannot_complete_old_handle(h):
    handle = h.claim()
    def renew_during_execution(_):
        h.store.backing.renew(handle, request_id="external-renew", now=10.0, ttl_seconds=30.0)
        return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)
    h.execute_hook = renew_during_execution
    result = h.run(handle)
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.verifications == []
    assert h.store.snapshot()["generations"][A] == 2


def test_complete_and_verification_receipt_commit_together_or_remain_unconfirmed(h):
    handle = h.claim()
    h.store.fail_complete = leases.StoreCommitUncertain("COMMIT_UNCERTAIN", "fixture commit ambiguity")
    result = h.run(handle)
    assert result.status is ctl.RunStatus.COMMIT_UNCERTAIN
    assert len(h.effects) == len(h.verifications) == 1
    assert h.store.calls.count("complete") == 1
    assert "quarantine" in h.store.calls
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        h.store.snapshot()


def test_complete_receipt_callback_failure_rolls_back_done_and_verification_together(h):
    handle = h.claim()
    h.store.reject_completed_transition = True
    result = h.run(handle)
    assert result.status is ctl.RunStatus.LEASE_FAILED
    state = h.store.snapshot()
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    assert state["leases"][handle.lease_id]["status"] == "ACTIVE"
    assert state["controller"]["runs"]["run-a"]["verification"] is None
    assert "ctl:run-a:complete" not in state["requests"]


def test_inflight_record_does_not_reexecute_after_controller_recreation(h):
    handle = h.claim()
    def mark_inflight(state):
        state["controller"]["runs"]["run-a"]["status"] = "IN_FLIGHT"
    h.store.backing._controller_update(request_id="ctl:run-a:prepare-0", now=10.0, apply=mark_inflight)
    h.controller = h.fresh()
    before = h.store.snapshot()
    result = h.run(handle)
    assert result.status is ctl.RunStatus.IN_FLIGHT
    assert h.store.snapshot() == before
    assert h.effects == h.verifications == []


def test_cross_project_binding_and_old_plan_cannot_reach_executor(h):
    handle = h.claim()
    caller, verifier = h.bindings(handle)
    fake = replace(caller.binding, project_id="other-project")
    caller = ctl.TrustedCall(fake, replace(caller.controller, current_binding=fake))
    result = h.run(handle, caller=caller, verification=verifier)
    assert result.status is ctl.RunStatus.BINDING_FAILED
    assert h.effects == h.verifications == []


def test_dispatch_target_dependency_is_rechecked_before_fake_dispatch(h):
    handle = h.claim(SUPER, run="run-super", agent="super",
                     dispatch_targets=(p.DispatchTarget("project", B, p.ExecutionRole.SUB),))
    caller, verifier = h.bindings(handle)
    target = p.DispatchTarget("project", B, p.ExecutionRole.SUB)
    binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(target,)))
    caller = ctl.TrustedCall(binding, replace(caller.controller, current_binding=binding))
    result = h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                   actions=(h.action(handle, p.Action.DISPATCH, target=target),))
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.effects == h.verifications == []


def test_denied_fake_dispatch_cannot_be_reissued_as_a_child_claim(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    h.execute_hook = lambda _: ctl.FakeExecutionReport(True, p.PlatformVerdict.DENY)
    assert h.run(handle, run_id="run-super", actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    assert A in h.store.snapshot()["controller"]["denied_tasks"]
    h.controller = h.fresh()
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="child-after-denial")
    assert len(h.effects) == 1


def test_replayed_done_run_does_not_execute_or_verify_twice(h):
    handle = h.claim()
    assert h.run(handle).status is ctl.RunStatus.DONE
    assert h.run(handle).status is ctl.RunStatus.DONE
    assert len(h.effects) == len(h.verifications) == 1
    with pytest.raises(TypeError):
        bool(h.run(handle))


def test_empty_execution_cannot_be_called_verified_completion(h):
    handle = h.claim()
    result = h.run(handle, actions=())
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.effects == h.verifications == []


def test_python_objects_are_not_authentication_and_runtime_boundary_is_explicit(h):
    assert "不是 Python 身份认证" in ctl.__doc__
    assert "本模块无法阻止任意 Python 回调执行真实副作用" in ctl.__doc__
    for unfinished in ("沙箱", "实际工具效果", "可信身份", "运行时隔离"):
        assert unfinished in ctl.BOUNDARY
    assert not hasattr(ctl, "main")
    assert not hasattr(ctl, "runner")


def reopened_controller(h):
    """以显式收据重开临时 store，不复用控制器的任何内存封阻/调用占用。"""
    backing = h.store.backing
    store = FakeStore(leases.LocalLeaseStore(backing.directory, identity=backing.identity))
    return ctl.OfflineController(store=store, clock=h.clock, executor=h.executor, verifier=h.verifier)


def run_on(h, controller, handle, run_id="run-a", actions=None):
    caller, verification = h.bindings(handle)
    return controller.run(run_id=run_id, handle=handle,
                          actions=(h.action(handle),) if actions is None else actions,
                          caller=caller, verification=verification)


@pytest.mark.parametrize("source", ["caller", "verifier"])
def test_entry_denial_persists_requested_dispatch_target_across_store_reopen(h, source):
    handle = h.claim(SUPER, run="run-super", agent="super")
    caller, verifier = h.bindings(handle)
    # 运行时 scope 额外声称包含 B，但 claim 意图只有 A；不得借此补认或一并封阻。
    binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(
        p.DispatchTarget("project", A, p.ExecutionRole.SUB), p.DispatchTarget("project", B, p.ExecutionRole.SUB))))
    caller = ctl.TrustedCall(binding, replace(caller.controller, current_binding=binding))
    if source == "caller":
        caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    else:
        verifier = replace(verifier, controller=replace(verifier.controller, platform_verdict=p.PlatformVerdict.DENY))
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {SUPER, A}
    assert state["controller"]["runs"]["run-super"]["dispatch_targets"] == [A]
    assert h.effects == h.verifications == []
    h.controller = reopened_controller(h)
    assert A not in {row["task_id"] for row in h.controller.schedule()["assignments"]}
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="other-branch")
    assert h.store.snapshot() == state
    assert h.effects == h.verifications == []


@pytest.mark.parametrize("fault", ["out-of-scope", "wrong-project", "wrong-binding", "wrong-target-role", "not-dispatch"])
def test_entry_denial_does_not_poison_unused_or_unbound_targets(h, fault):
    # 已认领为只读 Super；后续请求即使声称 scope 包含 A，也不能补认派发意图。
    handle = h.claim(SUPER, run="run-super", agent="super", dispatch_targets=())
    caller, verifier = h.bindings(handle)
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    if fault == "out-of-scope":
        action = replace(action, target=p.DispatchTarget("project", B, p.ExecutionRole.SUB))
    elif fault == "wrong-project":
        action = replace(action, target=p.DispatchTarget("other-project", A, p.ExecutionRole.SUB))
    elif fault == "wrong-binding":
        caller = replace(caller, controller=replace(caller.controller,
                         current_binding=replace(caller.binding, lease_generation=999)))
    elif fault == "wrong-target-role":
        target = p.DispatchTarget("project", A, p.ExecutionRole.VERIFIER)
        binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(target,)))
        caller = ctl.TrustedCall(binding, replace(caller.controller, current_binding=binding))
        action = replace(action, target=target)
    else:
        action = h.action(handle, p.Action.READ)
    caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    assert h.store.snapshot()["controller"]["denied_tasks"] == [SUPER]
    h.controller = reopened_controller(h)
    assert h.claim(A, run="unrelated-child").task_id == A
    assert h.effects == h.verifications == []


def test_entry_dispatch_denial_record_failure_quarantines_instead_of_allowing_child(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    caller, verifier = h.bindings(handle)
    caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    h.store.fail_update = lambda request: "entry-denied" in request
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    assert h.effects == h.verifications == []
    assert "quarantine" in h.store.calls
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        reopened_controller(h).schedule()


V, C = "AGOS-TSK-0004", "AGOS-TSK-0005"


def verification_plan():
    original = plan()
    return replace(original, tasks=(*original.tasks,
        leases.LocalTask(V, required_role="INDEPENDENT_VERIFIER", execution_role=p.ExecutionRole.VERIFIER),
        leases.LocalTask(C, required_capabilities=("python",), owned_files=("src/c.py",))),
        agents=(*original.agents, leases.LocalAgent("worker-2", capabilities=("python",))))


def acquire_verifier_task(h, request="verifier-task", now=10.0):
    return h.store.backing.acquire(project_id="project", plan_id="plan", plan_version=1,
                                  task_id=V, agent_id="verifier", expected_generation=0,
                                  request_id=request, now=now, ttl_seconds=20.0)


@pytest.mark.parametrize("timing", ["before-run", "before-transaction"])
def test_idle_profile_with_active_verifier_lease_cannot_verify(tmp_path, timing):
    h = Harness(tmp_path, verification_plan())
    handle = h.claim()
    if timing == "before-run":
        acquire_verifier_task(h)
    else:
        def race(request):
            if request == "ctl:run-a:verify-prepare":
                acquire_verifier_task(h)
        h.store.before_update = race
    result = h.run(handle)
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert "VERIFIER_RESOURCE_BUSY" in result.code
    state = h.store.snapshot()
    assert state["plan"]["agents"]["verifier"]["status"] == "IDLE"
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    assert not state["controller"]["runs"]["run-a"].get("verification_reservation")
    assert h.verifications == []
    assert "complete" not in h.store.calls


def test_verifier_reservation_excludes_other_runs_and_new_leases_then_releases(tmp_path):
    h = Harness(tmp_path, verification_plan())
    first = h.claim()
    second = h.claim(C, run="run-c", agent="worker-2")
    entered, release = Event(), Event()
    def hold_verification(_, report):
        entered.set()
        assert release.wait(5), "fixture: 等待释放验收回调超时"
        return report
    h.verify_hook = hold_verification
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(h.run, first)
        try:
            assert entered.wait(5), "fixture: 未进入验收回调"
            other = reopened_controller(h)
            state = h.store.snapshot()
            assert state["controller"]["runs"]["run-a"]["verification_reservation"]["status"] == "ACTIVE"
            assert V not in {row["task_id"] for row in other.schedule()["assignments"]}
            with pytest.raises(leases.LeaseRejected, match="AGENT_VERIFYING"):
                acquire_verifier_task(h)
            assert h.store.snapshot() == state
            result = run_on(h, other, second, "run-c")
            assert result.status is ctl.RunStatus.LEASE_FAILED
            assert "VERIFIER_RESOURCE_BUSY" in result.code
            assert len(h.verifications) == 1
        finally:
            release.set()
        assert future.result(timeout=5).status is ctl.RunStatus.DONE
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-a"]["verification_reservation"]["status"] == "RELEASED"
    assert acquire_verifier_task(h).agent_id == "verifier"


def test_failed_verification_retains_reservation_until_expiry(tmp_path):
    h = Harness(tmp_path, verification_plan())
    handle = h.claim()
    h.verify_hook = lambda _, report: replace(report, passed=False)
    assert h.run(handle).status is ctl.RunStatus.VERIFICATION_FAILED
    other = reopened_controller(h)
    assert V not in {row["task_id"] for row in other.schedule()["assignments"]}
    with pytest.raises(leases.LeaseRejected, match="AGENT_VERIFYING"):
        acquire_verifier_task(h)
    # 不静默清理失败占用；只在原绑定到期后允许新工作。
    h.clock.value = handle.expires_at
    assert acquire_verifier_task(h, now=handle.expires_at).agent_id == "verifier"


@pytest.mark.parametrize("phase", ["executor", "verifier", "claimed-gap"])
@pytest.mark.parametrize("same_controller", [False, True])
def test_concurrent_duplicate_run_is_read_only_and_original_finishes(h, phase, same_controller):
    handle = h.claim()
    entered, release = Event(), Event()
    def hold():
        entered.set()
        assert release.wait(5), "fixture: 等待释放原调用超时"
    if phase == "executor":
        def execute(_):
            hold()
            return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)
        h.execute_hook = execute
    elif phase == "verifier":
        def verify(_, report):
            hold()
            return report
        h.verify_hook = verify
    else:
        def before_verify(request):
            if request == "ctl:run-a:verify-prepare":
                hold()
        h.store.before_update = before_verify
    other = h.controller if same_controller else reopened_controller(h)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(h.run, handle)
        try:
            assert entered.wait(5), "fixture: 原调用未到达阻塞点"
            before = h.store.snapshot()
            expected = ctl.RunStatus.VERIFYING if phase == "verifier" else ctl.RunStatus.IN_FLIGHT
            result = run_on(h, other, handle)
            assert result.status is expected
            assert result.code == "RUN_ALREADY_IN_PROGRESS"
            assert h.store.snapshot() == before
            assert "quarantine" not in h.store.calls
            assert len(h.effects) == 1
        finally:
            release.set()
        assert future.result(timeout=5).status is ctl.RunStatus.DONE
    assert len(h.effects) == len(h.verifications) == 1
    assert run_on(h, other, handle).status is ctl.RunStatus.DONE
    assert h.store.snapshot()["controller"]["runs"]["run-a"]["status"] == "DONE"


def test_simultaneous_run_entry_has_one_owner_without_failure_record(h):
    handle = h.claim()
    barrier, entered, release = Barrier(2), Event(), Event()
    def enter_together(request):
        if ":enter:" in request:
            barrier.wait(timeout=5)
    def execute(_):
        entered.set()
        assert release.wait(5), "fixture: 等待释放执行回调超时"
        return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)
    h.store.before_update = enter_together
    h.execute_hook = execute
    other = ctl.OfflineController(store=h.store, clock=h.clock, executor=h.executor, verifier=h.verifier)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_on, h, controller, handle) for controller in (h.controller, other)]
        try:
            assert entered.wait(5), "fixture: 未进入唯一执行回调"
            done, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            assert len(done) == 1
            assert next(iter(done)).result().status is ctl.RunStatus.IN_FLIGHT
            assert len(h.effects) == 1
        finally:
            release.set()
        results = [future.result(timeout=5) for future in futures]
    assert {result.status for result in results} == {ctl.RunStatus.IN_FLIGHT, ctl.RunStatus.DONE}
    assert len(h.effects) == len(h.verifications) == 1
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-a"]["status"] == "DONE"
    assert "ctl:run-a:lease-failure" not in state["requests"]
    assert "quarantine" not in h.store.calls


def test_simultaneous_verification_prepare_has_exactly_one_reservation(tmp_path):
    h = Harness(tmp_path, verification_plan())
    first = h.claim()
    second = h.claim(C, run="run-c", agent="worker-2")
    barrier, entered, release = Barrier(2), Event(), Event()
    def meet_at_prepare(request):
        if request.endswith(":verify-prepare"):
            barrier.wait(timeout=5)
    def verify(_, report):
        entered.set()
        assert release.wait(5), "fixture: 等待释放唯一验收回调超时"
        return report
    h.store.before_update = meet_at_prepare
    h.verify_hook = verify
    other = ctl.OfflineController(store=h.store, clock=h.clock, executor=h.executor, verifier=h.verifier)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(run_on, h, controller, handle, run_id)
                   for controller, handle, run_id in ((h.controller, first, "run-a"), (other, second, "run-c"))]
        try:
            assert entered.wait(5), "fixture: 未进入唯一验收回调"
            done, _ = wait(futures, timeout=5, return_when=FIRST_COMPLETED)
            assert len(done) == 1
            rejected = next(iter(done)).result()
            assert rejected.status is ctl.RunStatus.LEASE_FAILED
            assert "VERIFIER_RESOURCE_BUSY" in rejected.code
            assert len(h.verifications) == 1
        finally:
            release.set()
        results = [future.result(timeout=5) for future in futures]
    assert {result.status for result in results} == {ctl.RunStatus.DONE, ctl.RunStatus.LEASE_FAILED}
    assert len(h.effects) == 2
    assert len(h.verifications) == 1
    assert "quarantine" not in h.store.calls


def test_verification_reservation_survives_completion_receipt_rollback(tmp_path):
    h = Harness(tmp_path, verification_plan())
    handle = h.claim()
    h.store.reject_completed_transition = True
    assert h.run(handle).status is ctl.RunStatus.LEASE_FAILED
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-a"]["verification_reservation"]["status"] == "ACTIVE"
    assert state["controller"]["runs"]["run-a"]["verification"] is None
    assert V not in {row["task_id"] for row in reopened_controller(h).schedule()["assignments"]}
    with pytest.raises(leases.LeaseRejected, match="AGENT_VERIFYING"):
        acquire_verifier_task(h)
    assert h.store.snapshot() == state


def test_busy_duplicate_cannot_be_reclassified_by_malformed_actions(h):
    handle = h.claim()
    def simulate_crashed_owner(state):
        state["controller"]["runs"]["run-a"]["invocation"] = "fixture-crashed-owner"
    h.store.backing._controller_update(request_id="fixture-owner", now=10.0, apply=simulate_crashed_owner)
    before = h.store.snapshot()
    result = run_on(h, reopened_controller(h), handle, actions=())
    assert result.status is ctl.RunStatus.IN_FLIGHT
    assert h.store.snapshot() == before
    assert h.effects == h.verifications == []


@pytest.mark.parametrize("offset", [0.0, 1.0, 86400.0])
@pytest.mark.parametrize("source", ["caller", "verifier"])
def test_expired_entry_denial_uses_claimed_intent_after_restart(h, offset, source, monkeypatch):
    handle = h.claim(SUPER, run="run-super", agent="super")
    intent = h.store.snapshot()["controller"]["runs"]["run-super"]["claim_intent"]
    assert intent["dispatch_targets"] == [{"project_id": "project", "task_id": A, "role": "SUB"}]
    h.clock.value = handle.expires_at + offset
    # 将逻辑时间推进持久化，再重建控制器；不能靠旧 clock floor 漏过到期分支。
    h.store.backing._controller_update(request_id="fixture:expired", now=h.clock.value, apply=lambda state: None)
    h.controller = reopened_controller(h)
    caller, verifier = h.bindings(handle)
    if source == "caller":
        caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    else:
        verifier = replace(verifier, controller=replace(verifier.controller, platform_verdict=p.PlatformVerdict.DENY))
    def no_qualification_check(*args, **kwargs):
        raise AssertionError("DENY 归因不能再次评估当前资格或使用 ALLOW 副本")
    monkeypatch.setattr(p, "evaluate", no_qualification_check)
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    result = h.run(handle, run_id="run-super", caller=caller, verification=verifier, actions=(action,))
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {SUPER, A}
    assert state["controller"]["runs"]["run-super"]["claim_intent"] == intent
    assert h.effects == h.verifications == []
    h.controller = reopened_controller(h)
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="expired-denial-other-branch")
    assert h.store.snapshot() == state
    assert h.effects == h.verifications == []


@pytest.mark.parametrize("forgery", ["different-target", "different-project", "wrong-generation", "empty-actions", "malformed-action"])
def test_expired_denial_cannot_replace_claimed_target_with_runtime_forgery(tmp_path, forgery):
    h = Harness(tmp_path, verification_plan())
    handle = h.claim(SUPER, run="run-super", agent="super")
    h.clock.value = handle.expires_at + 1
    h.store.backing._controller_update(request_id="fixture:expired", now=h.clock.value, apply=lambda state: None)
    h.controller = reopened_controller(h)
    caller, verifier = h.bindings(handle)
    target = p.DispatchTarget("project", C, p.ExecutionRole.SUB)
    binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(target,)))
    if forgery == "different-project":
        binding = replace(binding, project_id="forged-project", scope=p.ExecutionScope())
    elif forgery == "wrong-generation":
        binding = replace(binding, lease_generation=999)
    caller = ctl.TrustedCall(binding, p.ControllerSnapshot(binding, p.PlatformVerdict.DENY))
    actions = (h.action(handle, p.Action.DISPATCH, target=target),)
    if forgery == "empty-actions":
        actions = ()
    elif forgery == "malformed-action":
        actions = ({"action": "DISPATCH", "target": C},)
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=actions).status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {SUPER, A}
    assert state["controller"]["runs"]["run-super"]["claim_intent"]["dispatch_targets"][0]["task_id"] == A
    h.controller = reopened_controller(h)
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="forged-denial-child")
    assert h.claim(C, run="unrelated-work").task_id == C
    assert h.effects == h.verifications == []


def test_expired_allow_cannot_use_claimed_intent_as_current_authorization(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    before = h.store.snapshot()["controller"]["runs"]["run-super"]["claim_intent"]
    h.clock.value = handle.expires_at
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    result = h.run(handle, run_id="run-super", actions=(action,))
    assert result.status is ctl.RunStatus.POLICY_DENIED
    assert result.code == "BINDING_EXPIRED"
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-super"]["claim_intent"] == before
    assert state["controller"]["denied_tasks"] == []
    assert h.effects == h.verifications == []


def test_current_binding_cannot_expand_claimed_dispatch_intent(tmp_path):
    h = Harness(tmp_path, verification_plan())
    handle = h.claim(SUPER, run="run-super", agent="super")
    caller, verifier = h.bindings(handle)
    target = p.DispatchTarget("project", C, p.ExecutionRole.SUB)
    binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(target,)))
    caller = ctl.TrustedCall(binding, p.ControllerSnapshot(binding, p.PlatformVerdict.ALLOW))
    result = h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                   actions=(h.action(handle, p.Action.DISPATCH, target=target),))
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert "DISPATCH_NOT_CLAIMED" in result.code
    assert h.store.snapshot()["controller"]["denied_tasks"] == []
    assert h.effects == h.verifications == []


@pytest.mark.parametrize("targets", [None, [], ({"project_id": "project", "task_id": A, "role": "SUB"},),
    (p.DispatchTarget("other-project", A, p.ExecutionRole.SUB),),
    (p.DispatchTarget("project", A, p.ExecutionRole.VERIFIER),),
    (p.DispatchTarget("project", SUPER, p.ExecutionRole.SUPER),),
    (p.DispatchTarget("project", "AGOS-TSK-9999", p.ExecutionRole.SUB),)])
def test_invalid_claim_intent_is_rejected_atomically(h, targets):
    before = h.store.snapshot()
    with pytest.raises(ctl.ControllerRejected, match="CLAIM_INTENT"):
        h.claim(SUPER, run="run-super", agent="super", dispatch_targets=targets)
    assert h.store.snapshot() == before
    assert h.effects == h.verifications == []


@pytest.mark.parametrize("mutation", ["replace-target", "remove-intent", "remove-run", "change-expiry"])
def test_claimed_intent_cannot_be_changed_by_controller_update(h, mutation):
    h.claim(SUPER, run="run-super", agent="super")
    before = h.store.snapshot()
    def mutate(state):
        record = state["controller"]["runs"]["run-super"]
        if mutation == "replace-target":
            record["claim_intent"]["dispatch_targets"][0]["task_id"] = B
        elif mutation == "remove-intent":
            record.pop("claim_intent")
        elif mutation == "remove-run":
            state["controller"]["runs"].pop("run-super")
        else:
            record["claim_intent"]["expires_at"] += 100
    with pytest.raises(leases.LeaseRejected, match="CLAIM_INTENT_IMMUTABLE"):
        h.store.backing._controller_update(request_id="fixture:forge-intent", now=10.0, apply=mutate)
    assert h.store.snapshot() == before


def test_completion_callback_cannot_rewrite_claimed_intent_or_commit_done(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    before = h.store.snapshot()
    def rewrite(state, completed):
        state["controller"]["runs"]["run-super"]["claim_intent"]["dispatch_targets"][0]["task_id"] = B
    with pytest.raises(leases.LeaseRejected, match="CLAIM_INTENT_IMMUTABLE"):
        h.store.backing.complete(handle, request_id="fixture:rewrite-complete", now=10.0, _transition=rewrite)
    assert h.store.snapshot() == before


def test_sub_cannot_claim_dispatch_intent(h):
    before = h.store.snapshot()
    with pytest.raises(ctl.ControllerRejected, match="CLAIM_INTENT_ROLE_DENIED"):
        h.claim(dispatch_targets=(p.DispatchTarget("project", B, p.ExecutionRole.SUB),))
    assert h.store.snapshot() == before
    assert h.effects == h.verifications == []


def test_denial_of_historical_claim_survives_plan_revision_after_expiry(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    h.clock.value = handle.expires_at + 1
    h.store.backing.replace_plan(replace(plan(), version=2), expected_version=1,
                                request_id="fixture:revision-after-expiry", now=h.clock.value)
    h.controller = reopened_controller(h)
    caller, verifier = h.bindings(handle)
    caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert state["plan"]["version"] == 2
    assert state["controller"]["runs"]["run-super"]["claim_intent"]["plan_version"] == 1
    assert set(state["controller"]["denied_tasks"]) == {SUPER, A}
    h.controller = reopened_controller(h)
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="v2-child", plan_version=2)
    assert h.effects == h.verifications == []


def test_legacy_denied_record_cannot_schedule_child_after_restart(h):
    h.claim(SUPER, run="run-super", agent="super")
    def legacy(state):
        record = state["controller"]["runs"]["run-super"]
        record.pop("claim_intent")
        record["platform_denied"] = True
        record["status"] = "PLATFORM_DENIED"
        state["controller"]["denied_tasks"] = [SUPER]
    # 仅构造历史临时 fixture，不通过新事务接口制造可变意图。
    h.store.backing._io.update(legacy)
    h.controller = reopened_controller(h)
    with pytest.raises(ctl.ControllerRejected, match="DENIAL_INTENT_MISSING"):
        h.claim(A, run="legacy-child")
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        reopened_controller(h).schedule()
    assert h.effects == h.verifications == []


def deny_run_on(h, controller, handle, run_id):
    """可信平台 DENY；只读动作也不得清洗 claim 中已经固定的派发意图。"""
    caller, verifier = h.bindings(handle)
    caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    return controller.run(run_id=run_id, handle=handle, actions=(h.action(handle, p.Action.READ),),
                          caller=caller, verification=verifier)


def assert_denied_record(state, run_id):
    record = state["controller"]["runs"][run_id]
    assert record["status"] == record["code"] == "PLATFORM_DENIED"
    assert record["platform_denied"] is True
    assert record["verification"] is None


@pytest.mark.parametrize("phase", ["prepare", "executor", "accept", "verifier", "complete"])
@pytest.mark.parametrize("report_fault", ["success", "negative", "exception"])
def test_parent_denial_atomically_marks_active_child_and_preserves_other_done(tmp_path, phase, report_fault):
    h = Harness(tmp_path, verification_plan())
    child = h.claim()
    other = h.claim(C, run="run-c", agent="worker-2")
    assert h.run(other, run_id="run-c").status is ctl.RunStatus.DONE
    parent = h.claim(SUPER, run="run-super", agent="super")
    initial = h.store.snapshot()
    other_record = initial["controller"]["runs"]["run-c"]
    other_lease = initial["leases"][other.lease_id]
    entered, release = Event(), Event()
    def hold():
        entered.set()
        assert release.wait(5), "fixture: 等待释放子回调超时"
    def execute(_):
        if phase == "executor":
            hold()
            if report_fault == "exception":
                raise RuntimeError("fixture: 被拒绝后的执行异常")
        return ctl.FakeExecutionReport(not (phase == "executor" and report_fault == "negative"), p.PlatformVerdict.ALLOW)
    def verify(_, report):
        if phase == "verifier":
            hold()
            if report_fault == "exception":
                raise RuntimeError("fixture: 被拒绝后的验证异常")
        return replace(report, passed=False) if phase == "verifier" and report_fault == "negative" else report
    def before_update(request):
        if (phase == "prepare" and request == "ctl:run-a:prepare-0"
                or phase == "accept" and request == "ctl:run-a:accept-0"):
            hold()
    h.execute_hook, h.verify_hook = execute, verify
    h.store.before_update = before_update
    if phase == "complete":
        h.store.before_complete = lambda handle: hold()
    parent_controller = reopened_controller(h)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(h.run, child)
        try:
            assert entered.wait(5), "fixture: 子 run 未到达指定阶段"
            assert deny_run_on(h, parent_controller, parent, "run-super").status is ctl.RunStatus.PLATFORM_DENIED
            # 子回调尚未返回，父拒绝的同一次提交就必须留下完整拒绝终态。
            state = h.store.snapshot()
            assert_denied_record(state, "run-a")
            assert_denied_record(state, "run-super")
            assert state["controller"]["runs"]["run-c"] == other_record
            assert state["leases"][other.lease_id] == other_lease
            assert state["plan"]["tasks"][C]["status"] == "DONE"
            assert state["plan"]["tasks"][A]["status"] == "OPEN"
            assert state["leases"][child.lease_id]["status"] == "ACTIVE"
            before_replay = h.store.snapshot()
            assert run_on(h, reopened_controller(h), child).status is ctl.RunStatus.PLATFORM_DENIED
            assert h.store.snapshot() == before_replay
        finally:
            release.set()
        result = future.result(timeout=5)
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    assert result.code == "PLATFORM_DENIED"
    state = h.store.snapshot()
    assert_denied_record(state, "run-a")
    assert "ctl:run-a:complete" not in state["requests"]
    assert state["controller"]["runs"]["run-c"] == other_record
    counts = len(h.effects), len(h.verifications)
    h.controller = reopened_controller(h)
    assert h.run(child).status is ctl.RunStatus.PLATFORM_DENIED
    with pytest.raises(ctl.ControllerRejected):
        h.claim(A, run="replacement-child")
    assert (len(h.effects), len(h.verifications)) == counts
    assert "quarantine" not in h.store.calls


@pytest.mark.parametrize("status", ["CLAIMED", "IN_FLIGHT", "VERIFYING", "LEASE_FAILED"])
@pytest.mark.parametrize("path", ["replay", "failure-record"])
def test_persistent_task_denial_repairs_stale_run_status_after_restart(h, status, path):
    handle = h.claim()
    def legacy(state):
        state["controller"]["denied_tasks"] = [A]
        record = state["controller"]["runs"]["run-a"]
        record["status"] = status
        record["code"] = "PLATFORM_DENIED" if status == "LEASE_FAILED" else status
        record["platform_denied"] = False
    # 仅临时 fixture：模拟旧版跨 run 竞态留下的状态，不在正常事务中制造该不一致。
    h.store.backing._io.update(legacy)
    h.controller = reopened_controller(h)
    if path == "replay":
        result = h.run(handle)
    else:
        result = h.controller._record("run-a", handle, stage="fixture:failure-record",
                                      status="LEASE_FAILED", code="PLATFORM_DENIED")
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    assert result.code == "PLATFORM_DENIED"
    state = h.store.snapshot()
    assert_denied_record(state, "run-a")
    assert state["plan"]["tasks"][A]["status"] == "OPEN"
    assert state["leases"][handle.lease_id]["status"] == "ACTIVE"
    assert h.run(handle).status is ctl.RunStatus.PLATFORM_DENIED
    assert h.store.snapshot() == state
    assert h.effects == h.verifications == []


def test_done_predecessor_denial_blocks_preclaimed_child_without_rewriting_done(h):
    first = h.claim()
    assert h.run(first).status is ctl.RunStatus.DONE
    child = h.claim(B, run="run-b")
    before = h.store.snapshot()
    done_record = before["controller"]["runs"]["run-a"]
    done_lease = before["leases"][first.lease_id]
    counts = len(h.effects), len(h.verifications)
    assert deny_run_on(h, reopened_controller(h), first, "run-a").status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert state["controller"]["runs"]["run-a"] == done_record
    assert state["leases"][first.lease_id] == done_lease
    assert state["plan"]["tasks"][A]["status"] == "DONE"
    assert_denied_record(state, "run-b")
    h.controller = reopened_controller(h)
    assert h.run(child, run_id="run-b").status is ctl.RunStatus.PLATFORM_DENIED
    assert h.run(first).status is ctl.RunStatus.PLATFORM_DENIED
    assert B not in {row["task_id"] for row in h.controller.schedule()["assignments"]}
    # 原子引擎也不能被直接调用绕过同一依赖谓词。
    for change in (h.store.backing.complete, h.store.backing.renew):
        kwargs = {"ttl_seconds": 30.0} if change == h.store.backing.renew else {}
        with pytest.raises(leases.LeaseRejected, match="PLATFORM_DENIED"):
            change(child, request_id="fixture:blocked-change", now=10.0, **kwargs)
    assert h.store.snapshot() == state
    assert (len(h.effects), len(h.verifications)) == counts


@pytest.mark.parametrize("phase", ["prepare", "executor", "verifier", "complete"])
def test_predecessor_denial_during_preclaimed_child_prevents_completion(h, phase):
    first = h.claim()
    assert h.run(first).status is ctl.RunStatus.DONE
    child = h.claim(B, run="run-b")
    before = h.store.snapshot()
    done_record = before["controller"]["runs"]["run-a"]
    entered, release = Event(), Event()
    def hold():
        entered.set()
        assert release.wait(5), "fixture: 等待释放依赖任务超时"
    if phase == "executor":
        def execute(_):
            hold()
            return ctl.FakeExecutionReport(True, p.PlatformVerdict.ALLOW)
        h.execute_hook = execute
    elif phase == "verifier":
        def verify(_, report):
            hold()
            return report
        h.verify_hook = verify
    elif phase == "prepare":
        h.store.before_update = lambda request: hold() if request == "ctl:run-b:prepare-0" else None
    else:
        h.store.before_complete = lambda handle: hold()
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(h.run, child, run_id="run-b")
        try:
            assert entered.wait(5), "fixture: 未进入指定依赖竞态阶段"
            assert deny_run_on(h, reopened_controller(h), first, "run-a").status is ctl.RunStatus.PLATFORM_DENIED
            state = h.store.snapshot()
            assert_denied_record(state, "run-b")
            assert state["controller"]["runs"]["run-a"] == done_record
            assert state["plan"]["tasks"][A]["status"] == "DONE"
        finally:
            release.set()
        result = future.result(timeout=5)
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert_denied_record(state, "run-b")
    assert state["plan"]["tasks"][B]["status"] == "OPEN"
    assert state["leases"][child.lease_id]["status"] == "ACTIVE"
    assert "ctl:run-b:complete" not in state["requests"]
    counts = len(h.effects), len(h.verifications)
    assert run_on(h, reopened_controller(h), child, "run-b").status is ctl.RunStatus.PLATFORM_DENIED
    assert (len(h.effects), len(h.verifications)) == counts
    assert "quarantine" not in h.store.calls


def test_denial_between_schedule_and_claim_rechecks_dependencies_atomically(h):
    first = h.claim()
    assert h.run(first).status is ctl.RunStatus.DONE
    assert B in {row["task_id"] for row in h.controller.schedule()["assignments"]}
    h.store.before_acquire = lambda: deny_run_on(h, reopened_controller(h), first, "run-a")
    with pytest.raises(leases.LeaseRejected, match="PLATFORM_DENIED"):
        h.claim(B, run="run-b")
    state = h.store.snapshot()
    assert state["generations"].get(B, 0) == 0
    assert "run-b" not in state["controller"]["runs"]
    assert "ctl:run-b:claim" not in state["requests"]
    assert state["plan"]["tasks"][A]["status"] == "DONE"
    with pytest.raises(leases.LeaseRejected, match="PLATFORM_DENIED"):
        h.store.backing.acquire(project_id="project", plan_id="plan", plan_version=1,
                               task_id=B, agent_id="worker", expected_generation=0,
                               request_id="fixture:direct-acquire", now=10.0, ttl_seconds=20.0)
    assert h.store.snapshot() == state


def test_later_parent_denial_preserves_already_committed_legal_completions(h):
    parent = h.claim(SUPER, run="run-super", agent="super")
    action = h.action(parent, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    assert h.run(parent, run_id="run-super", actions=(action,)).status is ctl.RunStatus.DONE
    child = h.claim()
    assert h.run(child).status is ctl.RunStatus.DONE
    before = h.store.snapshot()
    counts = len(h.effects), len(h.verifications)
    assert deny_run_on(h, reopened_controller(h), parent, "run-super").status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert state["controller"]["runs"] == before["controller"]["runs"]
    assert state["leases"] == before["leases"]
    assert state["plan"] == before["plan"]
    assert set(state["controller"]["denied_tasks"]) == {SUPER, A}
    # 历史 DONE 不被改写，但当前重放请求不得把历史证据当作新的执行许可。
    assert run_on(h, reopened_controller(h), child).status is ctl.RunStatus.PLATFORM_DENIED
    assert run_on(h, reopened_controller(h), parent, "run-super", (action,)).status is ctl.RunStatus.PLATFORM_DENIED
    assert h.store.snapshot() == state
    assert (len(h.effects), len(h.verifications)) == counts


def test_denial_of_ancestor_blocks_transitive_preclaimed_work_without_erasing_done(tmp_path):
    original = verification_plan()
    chain = replace(original, tasks=tuple(replace(task, depends_on=(B,)) if task.task_id == C else task
                                         for task in original.tasks))
    h = Harness(tmp_path, chain)
    first = h.claim()
    assert h.run(first).status is ctl.RunStatus.DONE
    second = h.claim(B, run="run-b")
    assert h.run(second, run_id="run-b").status is ctl.RunStatus.DONE
    third = h.claim(C, run="run-c")
    before = h.store.snapshot()
    assert deny_run_on(h, reopened_controller(h), first, "run-a").status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    for run_id in ("run-a", "run-b"):
        assert state["controller"]["runs"][run_id] == before["controller"]["runs"][run_id]
    assert_denied_record(state, "run-c")
    counts = len(h.effects), len(h.verifications)
    assert run_on(h, reopened_controller(h), third, "run-c").status is ctl.RunStatus.PLATFORM_DENIED
    assert (len(h.effects), len(h.verifications)) == counts
    assert C not in {row["task_id"] for row in reopened_controller(h).schedule()["assignments"]}


def inherited_super_denial_fixture(tmp_path, *, completed_super=False):
    """A DONE -> claim S(依赖 A、意图 C) -> A DENY；不等同于对 S 的明确 DENY。"""
    original = verification_plan()
    local_plan = replace(original, tasks=tuple(replace(task, depends_on=(A,)) if task.task_id == SUPER else task
                                              for task in original.tasks))
    h = Harness(tmp_path, local_plan)
    ancestor = h.claim()
    assert h.run(ancestor).status is ctl.RunStatus.DONE
    target = p.DispatchTarget("project", C, p.ExecutionRole.SUB)
    parent = h.claim(SUPER, run="run-super", agent="super", dispatch_targets=(target,))
    if completed_super:
        caller, verifier = h.bindings(parent)
        binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(target,)))
        caller = ctl.TrustedCall(binding, p.ControllerSnapshot(binding, p.PlatformVerdict.ALLOW))
        action = h.action(parent, p.Action.DISPATCH, target=target)
        assert h.run(parent, run_id="run-super", caller=caller, verification=verifier,
                     actions=(action,)).status is ctl.RunStatus.DONE
    before = h.store.snapshot()
    assert deny_run_on(h, reopened_controller(h), ancestor, "run-a").status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert state["controller"]["denied_tasks"] == [A]
    assert state["controller"]["runs"]["run-a"] == before["controller"]["runs"]["run-a"]
    if completed_super:
        assert state["controller"]["runs"]["run-super"] == before["controller"]["runs"]["run-super"]
    else:
        assert_denied_record(state, "run-super")
        assert state["controller"]["runs"]["run-super"]["dispatch_targets"] == []
    assert C in {row["task_id"] for row in reopened_controller(h).schedule()["assignments"]}
    return h, ancestor, parent, before


@pytest.mark.parametrize("source", ["caller", "verifier"])
@pytest.mark.parametrize("expired", [False, True])
def test_explicit_super_denial_after_inherited_denial_attributes_claimed_child(tmp_path, source, expired):
    h, ancestor, parent, historical = inherited_super_denial_fixture(tmp_path)
    if expired:
        h.clock.value = parent.expires_at + 1
        h.store.backing._controller_update(request_id="fixture:expire-inherited", now=h.clock.value,
                                          apply=lambda state: None)
    h.controller = reopened_controller(h)
    caller, verifier = h.bindings(parent)
    if source == "caller":
        caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    else:
        verifier = replace(verifier, controller=replace(verifier.controller, platform_verdict=p.PlatformVerdict.DENY))
    action = h.action(parent, p.Action.DISPATCH, target=p.DispatchTarget("project", C, p.ExecutionRole.SUB))
    counts = len(h.effects), len(h.verifications)
    result = h.run(parent, run_id="run-super", caller=caller, verification=verifier, actions=(action,))
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {A, SUPER, C}
    assert state["controller"]["runs"]["run-super"]["dispatch_targets"] == [C]
    assert state["controller"]["runs"]["run-super"]["claim_intent"] == historical["controller"]["runs"]["run-super"]["claim_intent"]
    assert state["controller"]["runs"]["run-a"] == historical["controller"]["runs"]["run-a"]
    assert state["leases"][ancestor.lease_id] == historical["leases"][ancestor.lease_id]
    assert state["plan"]["tasks"][A]["status"] == "DONE"
    assert any(request.startswith("ctl:run-super:entry-denied:") for request in state["requests"])
    h.controller = reopened_controller(h)
    # 无新明确 DENY 的重放保持只读；不能借继承拒绝或新 run ID 清洗 C 的拒绝。
    assert h.run(parent, run_id="run-super", actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    with pytest.raises(ctl.ControllerRejected):
        h.claim(C, run="child-after-explicit-denial")
    assert h.store.snapshot() == state
    assert (len(h.effects), len(h.verifications)) == counts
    assert "quarantine" not in h.store.calls


@pytest.mark.parametrize("payload", ["different-target", "empty-actions", "malformed-action"])
def test_inherited_then_explicit_denial_never_uses_runtime_targets(tmp_path, payload):
    h, _, parent, historical = inherited_super_denial_fixture(tmp_path)
    caller, verifier = h.bindings(parent)
    forged_target = p.DispatchTarget("project", V, p.ExecutionRole.VERIFIER)
    binding = replace(caller.binding, scope=replace(caller.binding.scope, dispatch_targets=(forged_target,)))
    caller = ctl.TrustedCall(binding, p.ControllerSnapshot(binding, p.PlatformVerdict.DENY))
    actions = (h.action(parent, p.Action.DISPATCH, target=forged_target),)
    if payload == "empty-actions":
        actions = ()
    elif payload == "malformed-action":
        actions = ({"action": "DISPATCH", "target": V},)
    assert h.run(parent, run_id="run-super", caller=caller, verification=verifier,
                 actions=actions).status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {A, SUPER, C}
    assert state["controller"]["runs"]["run-super"]["claim_intent"] == historical["controller"]["runs"]["run-super"]["claim_intent"]
    h.controller = reopened_controller(h)
    with pytest.raises(ctl.ControllerRejected):
        h.claim(C, run="claimed-intent-child")
    assert h.claim(V, run="unrelated-verifier-task", agent="verifier").task_id == V


@pytest.mark.parametrize("change", [
    {"project_id": "forged-project"}, {"plan_id": "forged-plan"}, {"plan_version": 2},
    {"task_id": A}, {"agent_id": "worker"}, {"lease_id": "forged-lease"}, {"generation": 999},
    {"expires_at": 999.0}, {"execution_role": p.ExecutionRole.SUB}, {"owned_files": ("src/forged.py",)},
    {"execution_role": "SUPER"}, {"owned_files": []}, {"plan_version": True},
])
def test_forged_handle_cannot_attribute_denial_to_inherited_super(tmp_path, change):
    h, _, parent, _ = inherited_super_denial_fixture(tmp_path)
    # 同一实例先记住真实的继承拒绝，伪造 handle 仍不能进入故障归因/隔离分支。
    assert h.controller._persistent_denial_result("run-super", parent).status is ctl.RunStatus.PLATFORM_DENIED
    before = h.store.snapshot()
    memory = set(h.controller._task_denials)
    counts = len(h.effects), len(h.verifications)
    forged = replace(parent, **change)
    result = deny_run_on(h, h.controller, forged, "run-super")
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.store.snapshot() == before
    assert h.controller._task_denials == memory
    assert "quarantine" not in h.store.calls
    assert (len(h.effects), len(h.verifications)) == counts
    # 伪造请求不能把 C 封阻；只有后续对正确 run/handle 的明确 DENY 才能归因。
    assert deny_run_on(h, reopened_controller(h), parent, "run-super").status is ctl.RunStatus.PLATFORM_DENIED
    assert set(h.store.snapshot()["controller"]["denied_tasks"]) == {A, SUPER, C}


@pytest.mark.parametrize("run_id", ["run-a", "unknown-run"])
def test_wrong_run_id_cannot_record_explicit_super_denial(tmp_path, run_id):
    h, _, parent, _ = inherited_super_denial_fixture(tmp_path)
    before = h.store.snapshot()
    result = deny_run_on(h, h.controller, parent, run_id)
    assert result.status is ctl.RunStatus.LEASE_FAILED
    assert h.store.snapshot() == before
    assert "quarantine" not in h.store.calls
    h.controller = reopened_controller(h)
    assert h.claim(C, run="unaffected-child").task_id == C


def test_explicit_denial_after_inherited_denial_record_failure_blocks_restart(tmp_path):
    h, _, parent, _ = inherited_super_denial_fixture(tmp_path)
    controller = reopened_controller(h)
    controller.store.fail_update = lambda request: ":entry-denied:" in request
    counts = len(h.effects), len(h.verifications)
    result = deny_run_on(h, controller, parent, "run-super")
    assert result.status is ctl.RunStatus.PLATFORM_DENIED
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        reopened_controller(h).schedule()
    assert (len(h.effects), len(h.verifications)) == counts


def test_explicit_denial_after_inherited_denial_preserves_historical_done(tmp_path):
    h, _, parent, historical = inherited_super_denial_fixture(tmp_path, completed_super=True)
    counts = len(h.effects), len(h.verifications)
    assert deny_run_on(h, reopened_controller(h), parent, "run-super").status is ctl.RunStatus.PLATFORM_DENIED
    state = h.store.snapshot()
    assert set(state["controller"]["denied_tasks"]) == {A, SUPER, C}
    assert state["controller"]["runs"] == historical["controller"]["runs"]
    assert state["leases"] == historical["leases"]
    assert state["plan"] == historical["plan"]
    h.controller = reopened_controller(h)
    assert h.run(parent, run_id="run-super", actions=(h.action(parent, p.Action.READ),)).status is ctl.RunStatus.PLATFORM_DENIED
    with pytest.raises(ctl.ControllerRejected):
        h.claim(C, run="history-cannot-authorize-child")
    assert h.store.snapshot() == state
    assert (len(h.effects), len(h.verifications)) == counts


def test_legacy_missing_intent_denial_blocks_store_without_runtime_backfill(h):
    handle = h.claim(SUPER, run="run-super", agent="super")
    # 直接构造旧版临时磁盘 fixture；正常事务接口已禁止删除或补认意图。
    h.store.backing._io.update(lambda state: state["controller"]["runs"]["run-super"].pop("claim_intent"))
    h.clock.value = handle.expires_at + 1
    h.controller = reopened_controller(h)
    caller, verifier = h.bindings(handle)
    caller = replace(caller, controller=replace(caller.controller, platform_verdict=p.PlatformVerdict.DENY))
    action = h.action(handle, p.Action.DISPATCH, target=p.DispatchTarget("project", A, p.ExecutionRole.SUB))
    assert h.run(handle, run_id="run-super", caller=caller, verification=verifier,
                 actions=(action,)).status is ctl.RunStatus.PLATFORM_DENIED
    with pytest.raises(leases.LeaseRejected, match="STORE_BLOCKED"):
        reopened_controller(h).schedule()
    assert h.effects == h.verifications == []
