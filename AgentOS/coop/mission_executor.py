"""持久 Mission Task 执行循环。

本模块只协调已登记的 Mission，不启动原生进程；实际执行与独立验收由调用方注入。
所有状态先写入 Mission，再交给 CAS save，旧 lease/fencing token 不能覆盖新一代执行。
"""
from __future__ import annotations

import hashlib
import inspect
import json
import os
import uuid
from collections.abc import Callable
from typing import Any

from AgentOS.coop import coordination, protocol, scheduling
from AgentOS.core import identity, persistence, state
from AgentOS.core.errors import AgentOSError
from AgentOS.missions.decomposition import tasks
from AgentOS.missions.lifecycle.lifecycle import Mission
from AgentOS.missions.planning import planner
from AgentOS.reality import workspace
from AgentOS.verification.acceptance import reuse as acceptance_reuse
from AgentOS.verification.evidence import evidence as evidence_records

MAX_ATTEMPTS = 3
_UNSET = object()


def _call(fn: Callable, row: dict, result: Any = _UNSET, repo_root: str = "",
          checkpoint: Callable[[], None] | None = None) -> Any:
    """兼容旧签名；阶段保存只注入显式 keyword-only checkpoint 参数。"""
    options = {}
    try:
        params = inspect.signature(fn).parameters
        count = len([p for p in params.values()
                     if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)])
        parameter = params.get("checkpoint")
        if checkpoint is not None and parameter is not None and parameter.kind == parameter.KEYWORD_ONLY:
            options["checkpoint"] = checkpoint
    except (TypeError, ValueError):
        count = 3
    if result is _UNSET:
        return fn(row, **options) if count < 2 else fn(row, repo_root, **options)
    if count <= 1:
        return fn(result, **options)
    if count == 2:
        return fn(row, result, **options)
    return fn(row, result, repo_root, **options)


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     default=str, separators=(",", ":")).encode()).hexdigest()


def input_fingerprint(row: dict, mission: Mission, repo_root: str) -> str:
    """Return the digest of the explicitly configured input content closure."""
    execution = row.get("execution") or {}
    paths = execution.get("input_paths") or ()
    if not isinstance(paths, (list, tuple)) or not paths:
        raise AgentOSError(f"Task {row.get('task_id')} 未配置非空 execution.input_paths")
    dependency_evidence = {}
    for dep in row.get("depends_on", []):
        dependency = tasks.get(mission, dep)
        refs = dependency.get("evidence") or []
        dependency_evidence[dep] = [item for item in mission.evidence
                                    if item.get("id") in refs and evidence_records.outcome_of(item) == "PASS"]
    context = {
        "goal": row.get("goal", ""),
        "depends_on": row.get("depends_on", []),
        "dependency_evidence": dependency_evidence,
        "verify_argv": execution.get("verify_argv", []),
        "accepts": execution.get("accepts", []),
        "policy_version": execution.get("policy_version", "agentos-policy/1"),
    }
    if row.get("targets"):
        context["targets"] = coordination.normalize_targets(row["targets"])
    if row.get("owned_files"):
        context["owned_files"] = coordination.normalize_owned_files(row["owned_files"])
    # 旧契约仍默认独审；只有显式配置的普通工程直验改变绑定。
    if "independent_verification" in execution:
        context["independent_verification"] = execution["independent_verification"]
    try:
        return acceptance_reuse.fingerprint(paths, repo_root, context=context)
    except (OSError, ValueError, TypeError, AgentOSError) as exc:
        raise AgentOSError(f"Task {row.get('task_id')} 输入绑定失败：{exc}") from exc


# Backward-compatible private alias for adapters that imported the early API.
def _input_fingerprint(row: dict, mission: Mission, repo_root: str) -> str:
    return input_fingerprint(row, mission, repo_root)


def _normalise_receipt(receipt: Any, expected: str, *, require_independent: bool = True) -> dict:
    if receipt is True:
        return {"status": "UNKNOWN", "reason": "verifier returned bare True without receipt"}
    if receipt is False or receipt is None:
        return {"status": "FAIL", "reason": "verifier did not pass"}
    if not isinstance(receipt, dict):
        return {"status": "UNKNOWN", "reason": "verifier returned non-object receipt"}
    result = dict(receipt)
    result["status"] = str(result.get("status", result.get("outcome", "UNKNOWN"))).upper()
    if result["status"] in ("WAITING_APPROVAL", "WAITING_EVENT"):
        return result  # 等待不是通过，不要求也不伪造 PASS 指纹。
    if not result.get("verifier") and result.get("reviewer"):
        result["verifier"] = result["reviewer"]
    required = ("command", "reading", "verifier", "producer")
    missing = [key for key in required if not str(result.get(key) or "").strip()]
    if missing and result["status"] == "PASS":
        result["status"] = "UNKNOWN"
        result["reason"] = f"receipt 缺少独立验证字段：{missing}"
    bound = result.get("input_fingerprint") or result.get("content_fingerprint")
    if expected and bound != expected:
        result["status"] = "UNKNOWN"
        result["reason"] = "receipt fingerprint does not bind task input"
    if result["status"] == "PASS" and not bound:
        result["status"] = "UNKNOWN"
        result["reason"] = "PASS receipt has no content binding"
    if (require_independent and result["status"] == "PASS" and result.get("producer")
            and identity.agent_matches(result.get("verifier", ""), result["producer"])):
        result["status"] = "UNKNOWN"
        result["reason"] = "PASS receipt producer and verifier must be independent"
    return result


def configure(mission: Mission, task_id: str, *, input_paths, verify_argv,
              accepts=(), repo_root: str, by: str = "",
              independent_verification: bool = False) -> dict:
    """配置真实验证命令；普通工程直验，明确独审契约仍可要求独立身份。"""
    if not isinstance(independent_verification, bool):
        raise AgentOSError("independent_verification 必须为布尔值")
    mission.require_mutable()
    row = tasks.get(mission, task_id)
    if row.get("status") in ("RUNNING", "DONE"):
        raise AgentOSError(f"Task {task_id} 状态为 {row.get('status')}，不可重新配置")
    if not isinstance(input_paths, (list, tuple)) or not input_paths:
        raise AgentOSError("input_paths 必须是非空路径数组")
    if not isinstance(verify_argv, (list, tuple)) or not verify_argv:
        raise AgentOSError("verify_argv 必须是非空字符串数组")
    if any(not isinstance(path, str) or not path.strip() for path in input_paths):
        raise AgentOSError("input_paths 必须是非空字符串数组")
    if any(not isinstance(arg, str) or not arg.strip() for arg in verify_argv):
        raise AgentOSError("verify_argv 必须是非空字符串数组")
    paths = list(input_paths)
    argv = list(verify_argv)
    if any(not arg.strip() for arg in argv):
        raise AgentOSError("verify_argv 不得包含空参数")
    try:
        binding = workspace.content_binding(repo_root, paths)
    except (OSError, ValueError, TypeError) as exc:
        raise AgentOSError(f"Task {task_id} 输入绑定失败：{exc}") from exc
    accepted = evidence_records.validate_accepts(mission, accepts)
    row["execution"] = {**(row.get("execution") or {}),
                         "input_paths": paths, "verify_argv": argv,
                         "accepts": accepted, "source_binding": binding,
                         "independent_verification": independent_verification}
    row["input_fingerprint"] = input_fingerprint(row, mission, repo_root)
    row.setdefault("history", []).append({"at": tasks.now(), "event": "execution configured",
                                           "by": by, "input_paths": paths,
                                           "verify_argv": argv, "accepts": accepted})
    return row


def stale_acceptance(mission: Mission, repo_root: str) -> list[dict]:
    """历史 DONE 不改写；内容或验收漂移单列为失效，不能据其跳验或放行下游。"""
    from AgentOS.verification.acceptance import acceptance
    invalid = []
    for row in tasks.task_rows(mission):
        if row.get("status") != "DONE":
            continue
        refs = set(row.get("evidence") or [])
        evidence = [item for item in mission.evidence if item.get("id") in refs]
        reasons = tasks.task_evidence_gaps(mission, row)
        reasons += acceptance.evidence_revision_gaps(evidence, repo_root)
        config = row.get("execution") or {}
        if config.get("input_paths"):
            receipt = row.get("acceptance")
            try:
                current = input_fingerprint(row, mission, repo_root)
                if (_normalise_receipt(receipt, current, require_independent=
                        config.get("independent_verification", True)).get("status") != "PASS"
                        or not acceptance_reuse.reusable(
                            (receipt or {}).get("reuse_binding"),
                            paths=config["input_paths"], repo_root=repo_root,
                            context={"task_fingerprint": current}, evidence_ids=refs,
                            evidence_rows=evidence, kind=config.get("kind", "deterministic"),
                            require_independent=config.get("independent_verification", True))):
                    reasons.append({"kind": "task-acceptance-stale"})
            except (AgentOSError, ValueError, OSError) as exc:
                reasons.append({"kind": "task-input-unmeasurable", "detail": str(exc)})
        if reasons:
            invalid.append({"task_id": row["task_id"], "reasons": reasons,
                            "recovery": "保留历史 DONE；用新 Task ID 登记受影响范围的返修/重验任务"})
    return invalid


def ready_view(mission: Mission, *, root: str = "", repo_root: str = "") -> dict:
    """依赖判据复用 planner；内容失效仅阻断相关下游，不改写历史 DONE。"""
    view = planner.plan(mission, root=root)
    invalid = stale_acceptance(mission, repo_root) if repo_root else []
    affected = {item["task_id"] for item in invalid}
    while True:
        followers = {row["task_id"] for row in tasks.task_rows(mission)
                     if set(row.get("depends_on", [])) & affected}
        if followers <= affected:
            break
        affected.update(followers)
    ready = [item["task"] for item in [*view.get("ready", []), *view.get("needs_owner", [])]
             if item["task"] not in affected]
    view["ready_task_ids"] = sorted(ready)
    view["stale_acceptance"] = invalid
    return view


def stop_snapshot(mission: Mission, *, root: str = "", repo_root: str = "") -> dict:
    """可查询的停止快照，明确剩余工作与真实阻塞，而非只报自然语言。"""
    rows = tasks.task_rows(mission)
    view = ready_view(mission, root=root, repo_root=repo_root)
    return {
        "mission_id": mission.mission_id,
        "mission_status": mission.status,
        "tasks": {state: sorted(row["task_id"] for row in rows
                                 if row.get("status") == state)
                  for state in tasks.TASK_STATES},
        "ready": view["ready_task_ids"],
        "stale_acceptance": view["stale_acceptance"],
        "blockers": [{"task_id": row["task_id"], "blocker": row.get("blocker")}
                     for row in rows if row.get("status") == "BLOCKED"],
    }


def _recover_running(mission: Mission, by: str, root: str, repo_root: str) -> bool:
    changed = False
    for row in tasks.task_rows(mission):
        if row.get("status") == "RUNNING":
            resource_id = f"mission:{mission.mission_id}:task:{row['task_id']}"
            if coordination.get_active_lock(resource_id=resource_id, root=root):
                # A live lease owns the task; recovery here would be a split-brain steal.
                continue
            previous_owner = (row.get("owner") or {}).get("agent", "")
            if previous_owner and previous_owner != by:
                # 仅回收无活动执行租约的 RUNNING；用原生交接保留旧 owner 与复核记录。
                tasks.handoff(mission, row["task_id"], by, by=by, repo_root=repo_root)
            row["status"] = "READY"
            row.setdefault("history", []).append({
                "at": tasks.now(), "event": "recovered abandoned RUNNING task", "by": by,
                "previous_owner": previous_owner,
            })
            row["last_feedback"] = "previous execution had no durable completion receipt"
            execution = row.get("execution") or {}
            row["execution"] = {**execution, "recovered": True,
                                # 保留不可复用的屏障；旧会话带来的 token 必须拒写。
                                "fencing_token": f"REVOKED:{execution.get('generation', 0)}"}
            changed = True
    return changed


def _block(mission: Mission, row: dict, *, kind: str, evidence: str, by: str,
           token: str, release_condition: str) -> None:
    blocker = {"kind": kind, "evidence": evidence, "scope": row["task_id"],
               "release_condition": release_condition}
    tasks.set_state(mission, row["task_id"], "BLOCKED", reason=evidence,
                    blocker=blocker, by=by, fencing_token=token)


def publish_task_state(mission: Mission, *, root: str, task_id: str,
                       lock_id: str, lease_owner: str, fencing_token: str) -> None:
    """统一发布入口：租约短锁覆盖现读代际与 Mission CAS 落盘。

    回写消费者应先生成候选补丁，再在同一 task_lease_guard 内消费补丁；
    此入口只发布任务状态，不宣称能阻止未经入口的直接源码写入。
    """
    with coordination.task_lease_guard(lock_id=lock_id, owner=lease_owner, root=root) as lease:
        task_ref = f"mission:{mission.mission_id}:task:{task_id}"
        if lease.get("resource_id") != task_ref or lease.get("task_ref") != task_ref:
            raise coordination.LeaseLostError(f"Task {task_id} 执行租约不匹配（对象不匹配）")
        current = Mission.load(root, mission.mission_id)
        execution = tasks.get(current, task_id).get("execution") or {}
        if (execution.get("fencing_token") != fencing_token
                or execution.get("lease_id") != lock_id):
            raise coordination.LeaseLostError(f"Task {task_id} 代际已变或租约不匹配，拒绝旧结果发布")
        mission.save(root)


class _CheckpointError(AgentOSError):
    """阶段持久化失败必须向外报告，不得作为业务失败自动重放执行。"""


def _stage_checkpoint(mission: Mission, *, root: str, task_id: str, lock_id: str,
                      lease_owner: str, fencing_token: str) -> Callable[[], None]:
    # 每次工厂调用独立绑定代际，后继 Task 不会改变旧回调的授权对象。
    def checkpoint() -> None:
        try:
            publish_task_state(mission, root=root, task_id=task_id, lock_id=lock_id,
                               lease_owner=lease_owner, fencing_token=fencing_token)
        except coordination.LeaseLostError:
            raise
        except Exception as exc:
            raise _CheckpointError(f"Task {task_id} 阶段保存失败：{exc}") from exc
    return checkpoint


def _compile_runtime_result(mission: Mission, row: dict, *, root: str, repo_root: str,
                            checkpoint: Callable[[], None]) -> None:
    """原结果已持久化后派生知识；投影故障不回滚结果、不改变任务判据。"""
    raw = row["execution"].get("last_result")
    if not isinstance(raw, dict) or not ("result" in raw or "task_id" in raw):
        return
    payload = raw.get("result") if "result" in raw else raw
    task_ref = f"mission:{mission.mission_id}:task:{row['task_id']}"
    execution = row["execution"]
    digest = _hash(payload)
    paths = []
    try:
        from AgentOS.knowledge import compiler, writeback

        result = protocol.TaskResult.from_dict(payload)
        if (result.task_id != row["task_id"] or not result.fencing_token
                or result.fencing_token != execution["fencing_token"]):
            raise AgentOSError("TaskResult 与当前 Task/代际不匹配")
        validation = writeback.validate_changes(repo_root, result.knowledge_changes)
        compilation = compiler.compile_result(repo_root, result.to_dict(), task_ref=task_ref)
        if validation["status"] == "REFERENCES_VALID":
            paths = list(dict.fromkeys(change["target_ref"] for change in result.knowledge_changes or []))
    except (AgentOSError, OSError, ValueError, TypeError, AttributeError, ImportError) as exc:
        compilation = {"status": "UNKNOWN", "source_task_ref": task_ref, "events": [],
                       "deltas": [], "published": False, "content_verified": False,
                       "problems": [{"kind": "COMPILER_UNAVAILABLE",
                                     "detail": f"{type(exc).__name__}: {exc}"}]}
    execution["knowledge_compilation"] = compilation
    execution["result_digest"] = digest
    if not any(event.get("event") == "runtime result compiled" and event.get("result_digest") == digest
               for event in row["history"]):
        row["history"].append({"at": tasks.now(), "event": "runtime result compiled",
                               "result_digest": digest})
    checkpoint()
    index = {"status": "NOT_REQUIRED"}
    if paths:
        try:
            index = compiler.refresh(repo_root, root, paths=paths)
        except (AgentOSError, OSError, ValueError, TypeError, AttributeError, ImportError) as exc:
            index = {"status": "UNAVAILABLE", "reason": f"{type(exc).__name__}: {exc}"}
    execution["knowledge_index"] = index
    checkpoint()


def run_mission(root: str, mission_id: str, repo_root: str, execute: Callable,
                verify: Callable, *, max_attempts: int = MAX_ATTEMPTS,
                max_steps: int = 100, owner: str = "mission-executor") -> dict:
    """恢复并执行一个 Mission 的就绪 Task，直至无可继续任务或达到步数。

    ``execute`` 与 ``verify`` 是唯一业务扩展点。verify 必须返回带 ``status=PASS``
    且带 ``input_fingerprint``/``content_fingerprint`` 的 receipt；未知不会变绿。
    """
    if not callable(execute) or not callable(verify):
        raise AgentOSError("execute 与 verify 必须是可调用对象")
    if (not isinstance(max_attempts, int) or isinstance(max_attempts, bool)
            or not 1 <= max_attempts <= MAX_ATTEMPTS):
        raise AgentOSError(f"max_attempts 必须在 1..{MAX_ATTEMPTS} 内")
    if not isinstance(max_steps, int) or isinstance(max_steps, bool) or not 1 <= max_steps <= 100:
        raise AgentOSError("max_steps 必须是 1..100 的整数")
    root = persistence.store_root(root)
    repo_root = os.path.abspath(repo_root)
    mission = Mission.load(root, mission_id)
    if mission.status in state.TERMINAL:
        return stop_snapshot(mission, root=root, repo_root=repo_root)
    mission.require_mutable()
    owner = identity.require_text(owner, "owner")
    lease_owner = f"{owner}:{uuid.uuid4().hex}"
    if _recover_running(mission, owner, root, repo_root):
        mission.save(root)
    steps = 0
    contended = set()
    target_conflicts = []
    scheduling_blocked = {}
    while steps < max_steps:
        by_id = tasks.validate_dag(tasks.task_rows(mission))
        candidates = []
        for candidate in ready_view(mission, root=root, repo_root=repo_root)["ready_task_ids"]:
            if candidate in contended:
                continue
            reason, detail = scheduling.claimability(by_id[candidate], by_id, repo_root=repo_root)
            if reason:
                scheduling_blocked[candidate] = {"task_id": candidate, "reason": reason, "detail": detail}
            else:
                candidates.append(candidate)
        if not candidates:
            break
        task_id = candidates[0]
        row = tasks.get(mission, task_id)
        current_owner = (row.get("owner") or {}).get("agent", "")
        if current_owner and current_owner != owner:
            contended.add(task_id)
            continue
        if int(row.get("attempts", 0)) >= max_attempts:
            current_token = (row.get("execution") or {}).get("fencing_token", "")
            _block(mission, row, kind="attempt-budget-exhausted",
                   evidence="任务已达到最大尝试次数，拒绝再次执行", by=owner,
                   token=current_token, release_condition="提供新输入或人工解除阻塞")
            mission.save(root)
            continue
        try:
            lock = coordination.acquire_task_lease(
                task_ref=f"mission:{mission_id}:task:{task_id}", owner=lease_owner,
                targets=row.get("targets", ()), owned_files=row.get("owned_files", ()),
                ttl_seconds=1800, root=root, repo_root=repo_root)
        except AgentOSError as exc:
            # Another invocation owns the live lease; do not enter execute or steal work.
            if isinstance(exc, coordination.TargetConflictError) or "已被" in str(exc) or "持有锁" in str(exc):
                contended.add(task_id)
                if isinstance(exc, coordination.TargetConflictError):
                    target_conflicts.append({"task_id": task_id, "related": exc.related,
                                             "next_action": "复用现有任务，或缩小正式写入范围后重试"})
                continue
            raise
        setup_complete = False
        try:
            # 锁内重新读 CAS 快照，并复查真实依赖；所有 setup 失败也必须释放租约。
            mission = Mission.load(root, mission_id)
            mission.require_mutable()
            row = tasks.get(mission, task_id)
            reason, detail = scheduling.claimability(
                row, tasks.validate_dag(tasks.task_rows(mission)), repo_root=repo_root)
            if reason:
                scheduling_blocked[task_id] = {"task_id": task_id, "reason": reason, "detail": detail}
                contended.add(task_id)
                continue
            if (coordination.normalize_targets(row.get("targets", ())) != lock["targets"]
                    or coordination.normalize_owned_files(row.get("owned_files", ())) != lock["owned_files"]):
                raise AgentOSError(f"Task {task_id} 在租约授予期间目标发生变化；重新读取后重试")
            if (int(row.get("attempts", 0)) >= max_attempts
                    or task_id not in ready_view(mission, root=root, repo_root=repo_root)["ready_task_ids"]):
                continue
            token = f"{lock['lock_id']}:{row.get('execution', {}).get('generation', 0) + 1}"
            current_owner = (row.get("owner") or {}).get("agent", "")
            if current_owner and current_owner != owner:
                contended.add(task_id)
                continue
            tasks.claim(mission, task_id, owner, by=owner, repo_root=repo_root)
            row["execution"] = {**(row.get("execution") or {}), "generation":
                                row.get("execution", {}).get("generation", 0) + 1,
                                "fencing_token": token, "lease_id": lock["lock_id"],
                                "strategy": row.get("execution", {}).get("strategy", "default")}
            tasks.set_state(mission, task_id, "RUNNING", by=owner, fencing_token=token)
            # 尝试预算与 RUNNING 在同一次持久化中提交，执行前崩溃也不会白送尝试。
            row["attempts"] = int(row.get("attempts", 0)) + 1
            with coordination.task_lease_guard(lock_id=lock["lock_id"], owner=lease_owner, root=root):
                mission.save(root)
            setup_complete = True
            steps += 1
            baseline = input_fingerprint(row, mission, repo_root)
            row["input_fingerprint"] = baseline
            row["execution"]["baseline_fingerprint"] = baseline
            strategy = row["execution"].get("strategy", "default")
            row["execution"]["strategy_context"] = strategy
            checkpoint = _stage_checkpoint(
                mission, root=root, task_id=task_id, lock_id=lock["lock_id"],
                lease_owner=lease_owner, fencing_token=token)
            result = _call(execute, row, repo_root=repo_root, checkpoint=checkpoint)
            coordination.verify_task_lease(lock_id=lock["lock_id"], owner=lease_owner, root=root)
            after = input_fingerprint(row, mission, repo_root)
            row["input_fingerprint"] = after
            row["execution"]["after_fingerprint"] = after
            if isinstance(result, dict) and str(result.get("status", "")).upper() in (
                    "WAITING_APPROVAL", "WAITING_EVENT"):
                receipt = _normalise_receipt(result, after)
                receipt["status"] = str(result["status"]).upper()
            else:
                receipt = _normalise_receipt(_call(verify, row, result, repo_root, checkpoint=checkpoint), after,
                    require_independent=row["execution"].get("independent_verification", True))
            verified_at = input_fingerprint(row, mission, repo_root)
            if verified_at != after:
                receipt["status"] = "UNKNOWN"
                receipt["reason"] = "verification期间输入内容发生漂移"
            row["last_feedback"] = str(receipt.get("reason") or receipt.get("feedback") or "")
            row["execution"]["last_receipt"] = receipt
            serializable_result = result.to_dict() if isinstance(result, protocol.TaskResult) else result
            row["execution"]["last_result"] = (serializable_result if isinstance(
                serializable_result, (str, int, float, bool, type(None), dict, list)) else repr(serializable_result))
            observation = _hash({"fingerprint": after, "status": receipt.get("status"),
                                 "evidence": receipt.get("evidence", [])})
            previous_observation = row["execution"].get("last_observation")
            progressed = after != baseline or receipt.get("status") == "PASS"
            if previous_observation is not None and previous_observation != observation:
                progressed = progressed or receipt.get("status") in ("WAITING_APPROVAL", "WAITING_EVENT")
            row["execution"]["last_observation"] = observation
            if progressed:
                row["execution"]["no_progress"] = 0
            else:
                row["execution"]["no_progress"] = int(row["execution"].get("no_progress", 0)) + 1
            if receipt.get("status") == "PASS":
                config = row.get("execution") or {}
                configured_accepts = config.get("accepts") or []
                receipt_accepts = receipt.get("accepts", configured_accepts)
                if (not isinstance(receipt_accepts, (list, tuple))
                        or set(receipt_accepts) != set(configured_accepts)):
                    raise AgentOSError("独立验收 receipt.accepts 与已配置的验收契约不一致")
                evidence_id = "EV-TASK-" + _hash({"task": task_id, "receipt": receipt})[:16]
                command = str(receipt.get("command") or "")
                reading = str(receipt.get("reading") or "")
                artifact = str(receipt.get("artifact") or "")
                ref = f"{command} → {reading}; artifact={artifact}"
                evidence_records.add(
                    mission, evidence_id=evidence_id, kind="test", ref=ref,
                    accepts=configured_accepts, repo_root=repo_root,
                    outcome="PASS", source_paths=config.get("input_paths") or ())
                receipt["evidence"] = [evidence_id]
                receipt["reuse_binding"] = acceptance_reuse.bind(
                    paths=config["input_paths"], repo_root=repo_root,
                    context={"task_fingerprint": after}, producer=receipt["producer"],
                    reviewer=receipt["verifier"], evidence_ids=[evidence_id],
                    evidence_rows=mission.evidence, verdict="PASS",
                    kind=config.get("kind", "deterministic"),
                    require_independent=config.get("independent_verification", True))
                if row.get("handoff_review"):
                    # 执行与独审产物已改变交接快照，完成前消费原生接收方复核。
                    tasks.claim(mission, task_id, owner, by=owner, repo_root=repo_root)
                tasks.set_state(mission, task_id, "DONE", evidence=[evidence_id],
                                acceptance={**receipt, "input_fingerprint": after}, by=owner,
                                fencing_token=token, repo_root=repo_root)
            elif receipt.get("status") in ("WAITING_APPROVAL", "WAITING_EVENT"):
                row["blocker"] = {"kind": receipt.get("kind") or receipt["status"],
                                  "evidence": receipt.get("reason") or "等待真实外部条件",
                                  "scope": task_id,
                                  "release_condition": receipt.get("release_condition") or "提供授权或真实事件证据"}
                tasks.set_state(mission, task_id, receipt["status"], reason=receipt.get("reason", ""),
                                by=owner, fencing_token=token)
            else:
                if row["execution"]["no_progress"] >= 2:
                    row["execution"]["strategy"] = "isolated"
                    row["execution"]["isolation_required"] = True
                if row["attempts"] >= max_attempts:
                    _block(mission, row, kind="verification-failed", evidence=str(receipt), by=owner,
                           token=token, release_condition="提供新的可验证产物并重新运行")
                else:
                    row["status"] = "READY"
                    row["history"].append({"at": tasks.now(), "event": "retry scheduled",
                                           "by": owner, "feedback": row["last_feedback"]})
            publish_task_state(mission, root=root, task_id=task_id, lock_id=lock["lock_id"],
                               lease_owner=lease_owner, fencing_token=token)
            _compile_runtime_result(mission, row, root=root, repo_root=repo_root, checkpoint=checkpoint)
        except (coordination.LeaseLostError, _CheckpointError):
            # 失代际或阶段保存失败均不写失败状态，也不自动重放业务调用。
            raise
        except PermissionError as exc:
            if not setup_complete:
                raise
            _block(mission, row, kind="permission-denied", evidence=str(exc), by=owner,
                   token=token, release_condition="补齐授权后重新运行")
            publish_task_state(mission, root=root, task_id=task_id, lock_id=lock["lock_id"],
                               lease_owner=lease_owner, fencing_token=token)
        except Exception as exc:
            if not setup_complete:
                raise
            execution = row["execution"]
            execution["no_progress"] = int(execution.get("no_progress", 0)) + 1
            if execution["no_progress"] >= 2:
                execution["strategy"] = "isolated"
            if row["attempts"] >= max_attempts:
                _block(mission, row, kind="execution-error", evidence=f"{type(exc).__name__}: {exc}",
                       by=owner, token=token, release_condition="修复执行错误后重新运行")
            else:
                row["status"] = "READY"
                row["last_feedback"] = f"{type(exc).__name__}: {exc}"
            publish_task_state(mission, root=root, task_id=task_id, lock_id=lock["lock_id"],
                               lease_owner=lease_owner, fencing_token=token)
        finally:
            coordination.release_lock(lock_id=lock["lock_id"], owner=lease_owner, root=root)
    snapshot = stop_snapshot(mission, root=root, repo_root=repo_root)
    if target_conflicts:
        snapshot["target_conflicts"] = target_conflicts
    if scheduling_blocked:
        snapshot["scheduling_blocked"] = list(scheduling_blocked.values())
    return snapshot
