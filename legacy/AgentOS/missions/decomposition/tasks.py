"""Mission 内的持久任务 DAG；coop task id 只作为可选执行映射。"""
from __future__ import annotations

import hashlib
import inspect
import json

from AgentOS.core import persistence
from AgentOS.core.errors import AgentOSError
from AgentOS.core.identity import check_id, now, require_text
from AgentOS.reality import workspace
from AgentOS.verification.evidence import evidence as evidence_mod

#: 可执行任务与 Agent 档案共用的职责闭集；新增可执行任务必须落在此闭集内。
#: 历史 DONE 任务保留创建时的自定义角色，不因事后收紧合同而让整轮排期失败。
AGENT_ROLES = (
    "MISSION_OWNER",
    "DOMAIN_ENGINEER",
    "INTEGRATION_OWNER",
    "CHALLENGER",
    "INDEPENDENT_VERIFIER",
)

# OPEN remains a wire-compatible legacy state. New execution is driven by the
# explicit states below; the executor upgrades OPEN to READY before running.
TASK_STATES = ("OPEN", "READY", "RUNNING", "WAITING_APPROVAL", "WAITING_EVENT",
               "BLOCKED", "DONE")


def canonical_role(value) -> str:
    """把 `domain-engineer` / `DOMAIN_ENGINEER` 等写法归一为闭集成员。"""
    role = require_text(value, "role").upper().replace("-", "_")
    if role not in AGENT_ROLES:
        raise AgentOSError(f"角色必须是 {AGENT_ROLES} 之一，收到 {value!r}")
    return role


def task_rows(mission) -> list[dict]:
    return mission.data.setdefault("tasks", [])


def validate_dag(rows: list[dict]) -> dict[str, dict]:
    """校验完整 DAG，包括已完成节点；坏数据不得被静默当成空排期。"""
    if not isinstance(rows, list):
        raise AgentOSError("Mission.tasks 必须是数组")
    by_id = {}
    for row in rows:
        if not isinstance(row, dict):
            raise AgentOSError("Task 必须是对象")
        task_id = row.get("task_id")
        check_id("TSK", task_id)
        if task_id in by_id:
            raise AgentOSError(f"Task id 重复：{task_id}")
        if row.get("status") not in TASK_STATES:
            raise AgentOSError(f"Task {task_id} 状态非法：{row.get('status')!r}")
        deps = row.get("depends_on")
        if not isinstance(deps, list) or any(not isinstance(dep, str) for dep in deps):
            raise AgentOSError(f"Task {task_id} depends_on 必须是字符串数组")
        by_id[task_id] = row
    followers = {task_id: [] for task_id in by_id}
    remaining = {}
    for task_id, row in by_id.items():
        deps = set(row["depends_on"])
        missing = sorted(deps - by_id.keys())
        if missing:
            raise AgentOSError(f"Task {task_id} 依赖不存在的 Task：{missing}")
        remaining[task_id] = len(deps)
        for dep in deps:
            followers[dep].append(task_id)
    ready = [task_id for task_id, count in remaining.items() if count == 0]
    visited = 0
    while ready:
        current = ready.pop()
        visited += 1
        for follower in followers[current]:
            remaining[follower] -= 1
            if remaining[follower] == 0:
                ready.append(follower)
    if visited != len(by_id):
        raise AgentOSError(f"Task 依赖成环：{sorted(k for k, n in remaining.items() if n)}")
    return by_id


def get(mission, task_id: str) -> dict:
    for row in task_rows(mission):
        if row["task_id"] == task_id:
            return row
    raise AgentOSError(f"Mission {mission.mission_id} 没有 Task {task_id!r}")


def related(root: str, *, targets=(), owned_files=(), repo_root: str = "") -> dict:
    """跨 Mission 查询公共目标元数据；相同身份不是算法等价或完成证明。

    不读取会话、邮件或研究正文；坏 Mission 具名返回 UNKNOWN，而非静默漏掉。
    显式 repo_root 时比较仓内物理别名；默认保留词法比较，返回仍为逻辑路径。
    """
    from AgentOS.coop import coordination, scheduling
    from AgentOS.missions.lifecycle.lifecycle import Mission

    requested = coordination.normalize_targets(targets)
    files = scheduling.write_paths(owned_files, repo_root)
    rows, unresolved = [], []
    for mission_id in persistence.list_missions(persistence.store_root(root)):
        try:
            mission = Mission.load(persistence.store_root(root), mission_id)
            task_list = mission.data.get("tasks", [])
            if not isinstance(task_list, list):
                raise AgentOSError("Mission.tasks 必须是数组")
            for row in task_list:
                if not isinstance(row, dict):
                    raise AgentOSError("Mission Task 必须是对象")
                actual = coordination.normalize_targets(row.get("targets", ()))
                owned = coordination.normalize_owned_files(row.get("owned_files", ()))
                same = any(coordination._target_overlap(a, b)
                           for a in requested for b in actual)
                physical = scheduling.write_paths(owned, repo_root)
                overlap = any(coordination._path_overlap(a, b) for a in files for b in physical)
                if same or overlap:
                    rows.append({"mission_id": mission_id, "task_id": row.get("task_id"),
                                 "targets": actual, "owned_files": owned,
                                 "status": row.get("status"), "owner": row.get("owner"),
                                 "evidence": row.get("evidence", []),
                                 "relation": "SAME_TARGET" if same else "WRITE_SCOPE_OVERLAP"})
        except (AgentOSError, OSError, ValueError, TypeError) as exc:
            unresolved.append({"mission_id": mission_id, "reason": str(exc)})
    return {"tasks": rows, "unresolved": unresolved,
            "status": "PARTIAL" if unresolved else "COMPLETE"}


def add(mission, *, task_id: str, goal: str, owner_role: str,
        depends_on=(), coop_task: str = "", source_refs=(), by: str = "",
        required_capabilities=(), owned_files=(), acceptance=(),
        input_fingerprint: str = "", targets=()) -> dict:
    """创建 OPEN 任务；owner_role 与 Agent 档案共用五类职责合同。

    接受大小写及连字符别名，存为大写下划线形式；拒绝自定义职责。
    历史 DONE 记录不追溯改写，其角色不参与可执行任务匹配。
    """
    mission.require_mutable()
    check_id("TSK", task_id)
    if any(row["task_id"] == task_id for row in task_rows(mission)):
        raise AgentOSError(f"Task 已存在：{task_id}")
    goal = require_text(goal, "task goal")
    owner_role = canonical_role(owner_role)
    from AgentOS.coop.coordination import normalize_owned_files, normalize_targets

    normalized_targets = normalize_targets(targets)
    normalized_files = normalize_owned_files(owned_files)
    execution_fields = {"targets": normalized_targets} if normalized_targets else {}
    if normalized_files:
        execution_fields["owned_files"] = normalized_files
    if not isinstance(required_capabilities, (list, tuple)):
        raise AgentOSError("required_capabilities 必须是字符串数组")
    if required_capabilities:
        execution_fields["required_capabilities"] = list(dict.fromkeys(
            require_text(value, "required_capabilities") for value in required_capabilities))
    known = {row["task_id"] for row in task_rows(mission)}
    dependencies = tuple(dict.fromkeys(str(value).strip() for value in depends_on if str(value).strip()))
    references = tuple(dict.fromkeys(require_text(ref, "--source-ref") for ref in source_refs))
    if not isinstance(acceptance, (list, tuple)):
        raise AgentOSError("acceptance 必须是对象数组")
    acceptance_rows = []
    for criterion in acceptance:
        if not isinstance(criterion, dict):
            raise AgentOSError("acceptance 条目必须是对象")
        statement = require_text(criterion.get("statement"), "acceptance.statement")
        acceptance_rows.append({**criterion, "statement": statement})
    if input_fingerprint and not isinstance(input_fingerprint, str):
        raise AgentOSError("input_fingerprint 必须是字符串")
    missing = sorted(set(dependencies) - known)
    if missing:
        raise AgentOSError(f"Task 依赖必须先存在于同一 Mission：{missing}")
    row = {
        "task_id": task_id, "goal": goal, "owner": {"role": owner_role, "agent": ""},
        "depends_on": list(dependencies), "coop_task": str(coop_task or "").strip(),
        "source_refs": list(references), "status": "OPEN", "evidence": [],
        "history": [{"at": now(), "event": "created", "by": str(by or "")}],
        "acceptance": acceptance_rows, "input_fingerprint": input_fingerprint,
        "attempts": 0, "last_feedback": "", "blocker": None,
    }
    row.update(execution_fields)
    validate_dag([*task_rows(mission), row])
    task_rows(mission).append(row)
    mission.log(f"task {task_id} created", by)
    return row


def _request_key(request: dict) -> str:
    """精确目的与契约键；仅用于幂等创建，不判断自然语言近义或算法等价。"""
    from AgentOS.coop import coordination

    acceptance = request.get("acceptance", ())
    if not isinstance(acceptance, (list, tuple)):
        raise AgentOSError("acceptance 必须是对象数组")
    criteria = []
    for row in acceptance:
        if not isinstance(row, dict):
            raise AgentOSError("acceptance 条目必须是对象")
        criteria.append({**row, "statement": require_text(row.get("statement"), "acceptance.statement")})
    owner = request.get("owner") or {}
    key = {"goal": require_text(request.get("goal"), "task goal"),
           "owner_role": canonical_role(request.get("owner_role") or owner.get("role")),
           "targets": sorted(coordination.normalize_targets(request.get("targets", ())),
                             key=lambda row: (row["ref"], row["scope"], row["intent"])),
           "acceptance": criteria,
           "owned_files": sorted(coordination.normalize_owned_files(request.get("owned_files", ()))),
           "coop_task": str(request.get("coop_task") or "").strip(),
           "input_fingerprint": request.get("input_fingerprint") or ""}
    for name in ("depends_on", "source_refs", "required_capabilities"):
        values = request.get(name) or ()
        if not isinstance(values, (list, tuple)):
            raise AgentOSError(f"{name} 必须是数组")
        key[name] = sorted({require_text(value, name) for value in values})
    return json.dumps(key, ensure_ascii=False, sort_keys=True)


def create_or_reuse(root: str, mission_id: str, **add_kwargs) -> dict:
    """在现有协调短锁中原子复用精确请求或创建并保存，不新建任务总账。

    近义目标只是 related 候选；DONE 不未经重验自动复用，跨 Mission 的
    本地依赖也不因 TaskID 文本相同而冒充同一 producer。
    """
    from AgentOS.coop import coordination
    from AgentOS.core import state
    from AgentOS.missions.lifecycle.lifecycle import Mission

    bound = inspect.signature(add).bind(None, **add_kwargs)
    bound.apply_defaults()
    request = {key: value for key, value in bound.arguments.items() if key != "mission"}
    check_id("TSK", request["task_id"])
    key = _request_key(request)
    root = persistence.store_root(root)
    unresolved = []
    with coordination._lock(coordination._directory(root)):
        mission = Mission.load(root, mission_id)
        mission.require_mutable()
        if request.get("targets"):
            for other_id in persistence.list_missions(root):
                try:
                    other = Mission.load(root, other_id)
                    if other.status in state.TERMINAL:
                        continue
                    for row in task_rows(other):
                        if row.get("status") == "DONE" or not row.get("targets"):
                            continue
                        if other_id != mission_id and (request.get("depends_on") or row.get("depends_on")):
                            continue
                        if _request_key(row) == key:
                            return {"created": False, "mission_id": other_id, "task": row,
                                    "unresolved": unresolved}
                except (AgentOSError, OSError, ValueError, TypeError) as exc:
                    unresolved.append({"mission_id": other_id, "reason": str(exc)})
        row = add(mission, **add_kwargs)
        mission.save(root)
        return {"created": True, "mission_id": mission_id, "task": row,
                "unresolved": unresolved}


def _handoff_snapshot(mission, row: dict, repo_root: str) -> dict:
    evidence = sorted(mission.data.get("evidence") or [], key=lambda item: item.get("id", ""))
    evidence_digest = hashlib.sha256(json.dumps(
        evidence, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")).hexdigest()
    return {
        "task_id": row["task_id"], "goal": row["goal"], "task_status": row["status"],
        "mission_status": mission.data.get("status", ""),
        "repo_revision": workspace.revision(repo_root),
        "repo_clean": workspace.is_clean(repo_root),
        "evidence_count": len(evidence), "evidence_sha256": evidence_digest,
    }


def _accept_handoff(mission, row: dict, agent: str, repo_root: str) -> dict:
    review = row.get("handoff_review")
    if not isinstance(review, dict) or review.get("to") != agent:
        raise AgentOSError(f"Task {row['task_id']} 没有交给 {agent} 的待接收交接")
    current = _handoff_snapshot(mission, row, repo_root)
    offered = review.get("offered_snapshot") or {}
    previous_review = review.get("accepted_snapshot") or {}
    review.update({
        "status": "ACCEPTED", "accepted_by": agent, "accepted_at": now(),
        "changed_since_handoff": sorted(
            key for key, value in current.items() if offered.get(key) != value),
        "changed_since_previous_review": sorted(
            key for key, value in current.items() if key in previous_review
            and previous_review[key] != value),
        "accepted_snapshot": current,
    })
    row["history"].append({"at": now(), "event": f"handoff reviewed by {agent}",
                           "by": agent})
    mission.log(f"task {row['task_id']} handoff reviewed by {agent}", agent)
    return row


def claim(mission, task_id: str, agent: str, *, by: str = "",
          repo_root: str = "") -> dict:
    mission.require_mutable()
    row = get(mission, task_id)
    agent = require_text(agent, "--agent")
    current = row["owner"].get("agent", "")
    if current and current != agent:
        raise AgentOSError(f"Task {task_id} 已由 {current} 持有；需由 Mission Owner 显式处理交接")
    row["owner"]["agent"] = agent
    row["history"].append({"at": now(), "event": f"owner -> {agent}", "by": by or agent})
    mission.log(f"task {task_id} claimed by {agent}", by or agent)
    review = row.get("handoff_review")
    if review and review.get("status") in ("PENDING", "ACCEPTED"):
        _accept_handoff(mission, row, agent, repo_root or persistence.REPO_ROOT)
    return row


def handoff(mission, task_id: str, to: str, *, by: str = "",
            repo_root: str = "") -> dict:
    mission.require_mutable()
    row = get(mission, task_id)
    to = require_text(to, "--to")
    previous = row["owner"].get("agent", "")
    if not previous:
        raise AgentOSError(f"Task {task_id} 尚无 owner ⇒ 先 claim，再交接")
    if row["status"] == "DONE":
        raise AgentOSError(f"Task {task_id} 已 DONE，不能交接")
    if previous == to:
        raise AgentOSError(f"交接对象与当前 owner 相同：{to}")
    previous_review = row.get("handoff_review")
    if previous_review:
        row.setdefault("handoff_history", []).append(previous_review)
    row["handoff_review"] = {
        "status": "PENDING", "from": previous, "to": to, "offered_at": now(),
        "offered_by": by or previous,
        "offered_snapshot": _handoff_snapshot(
            mission, row, repo_root or persistence.REPO_ROOT),
    }
    row["owner"]["agent"] = to
    row["history"].append({"at": now(), "event": f"owner {previous} -> {to}",
                           "by": by or to})
    mission.log(f"task {task_id} handoff {previous} -> {to}", by or to)
    return row


def task_evidence_gaps(mission, row: dict) -> list[dict]:
    """返回 Task evidence 的结构缺口；不检查源码版本（归 acceptance 负责）。

    ``outcome_of`` 会从显式 outcome 或 ref 读数派生结果；只有 PASS
    能支撑 Task DONE，UNKNOWN/FAIL 即使 evidence id 已登记也不行。
    """
    refs = row.get("evidence") or ()
    if not isinstance(refs, (list, tuple)) or not refs:
        return [{"kind": "task-evidence-missing", "evidence": ["evidence id"]}]
    by_id = {item.get("id"): item for item in mission.evidence}
    gaps = []
    for ref in dict.fromkeys(refs):
        evidence = by_id.get(ref)
        if evidence is None:
            gaps.append({"kind": "task-evidence-missing", "evidence": ref,
                         "detail": f"Task 引用的 evidence {ref} 未登记"})
            continue
        outcome = evidence_mod.outcome_of(evidence)
        if outcome != "PASS":
            gaps.append({"kind": "task-evidence-not-passing", "evidence": ref,
                         "outcome": outcome,
                         "detail": f"Evidence {ref} outcome={outcome}，只有 PASS 可支撑 Task DONE"})
    return gaps


def _missing_evidence_refs(mission, row: dict) -> list[str]:
    return [gap["evidence"] for gap in task_evidence_gaps(mission, row)
            if gap["kind"] == "task-evidence-missing"]


def set_state(mission, task_id: str, status: str, *, evidence=(), reason: str = "",
              by: str = "", repo_root: str = "", acceptance=None, blocker=None,
              fencing_token: str = "") -> dict:
    mission.require_mutable()
    row = get(mission, task_id)
    if status not in TASK_STATES:
        raise AgentOSError("Task 状态只允许 OPEN / READY / RUNNING / WAITING_APPROVAL / WAITING_EVENT / BLOCKED / DONE")
    refs = tuple(dict.fromkeys(str(value).strip() for value in evidence if str(value).strip()))
    current_token = ((row.get("execution") or {}).get("fencing_token") or "")
    if current_token and fencing_token != current_token:
        raise AgentOSError(f"Task {task_id} fencing token 已过期；拒绝僵尸写入")

    # 终态分支先处理，所有拒绝路径都不能先写 blocker/evidence。
    if row["status"] == "DONE":
        same_evidence = tuple(row.get("evidence") or ()) == refs
        same_acceptance = acceptance is None or acceptance == row.get("acceptance")
        if (status == "DONE" and same_evidence and same_acceptance
                and not task_evidence_gaps(mission, row)):
            return row
        raise AgentOSError(f"Task {task_id} 已 DONE；终态不可改写（完成内容发生漂移）")

    blocker_value = None
    if status == "BLOCKED":
        if not require_text(reason, "--reason"):
            raise AgentOSError("BLOCKED 必须写明解除阻塞所需行动")
        if not isinstance(blocker, dict):
            blocker = {"kind": "blocked", "evidence": reason, "scope": task_id,
                       "release_condition": reason}
        required = ("kind", "evidence", "scope", "release_condition")
        missing_blocker = [key for key in required if not str(blocker.get(key) or "").strip()]
        if missing_blocker:
            raise AgentOSError(f"BLOCKED blocker 缺少字段：{missing_blocker}")
        blocker_value = {key: blocker[key] for key in required}

    acceptance_value = None
    if status == "DONE":
        review = row.get("handoff_review")
        if review:
            if review.get("status") != "ACCEPTED":
                raise AgentOSError(f"Task {task_id} 的接收方尚未复核交接；请接收方执行 task claim")
            current = _handoff_snapshot(
                mission, row, repo_root or persistence.REPO_ROOT)
            accepted = review.get("accepted_snapshot") or {}
            changed = sorted(key for key, value in current.items()
                             if accepted.get(key) != value)
            if changed:
                raise AgentOSError(
                    f"Task {task_id} 的交接复核已过期（变化：{changed}）；"
                    "请接收方重新执行 task claim")
        if not row["owner"].get("agent"):
            raise AgentOSError(f"Task {task_id} 无 owner ⇒ 先 claim")
        unfinished = []
        invalid_evidence = {}
        for dep in row["depends_on"]:
            dependency = get(mission, dep)
            if dependency["status"] != "DONE":
                unfinished.append(dep)
            else:
                gaps = task_evidence_gaps(mission, dependency)
                if gaps:
                    invalid_evidence[dep] = gaps
        if unfinished:
            raise AgentOSError(f"Task {task_id} 的前置任务未完成：{unfinished}")
        if invalid_evidence:
            raise AgentOSError(
                f"Task {task_id} 的 DONE 前置任务缺少有效 evidence：{invalid_evidence}")
        candidate = {"evidence": list(refs)}
        evidence_gaps = task_evidence_gaps(mission, candidate)
        if evidence_gaps:
            raise AgentOSError(
                f"DONE 需引用通过的已登记 evidence；缺口：{evidence_gaps}")
        if acceptance is not None:
            if not isinstance(acceptance, dict) or acceptance.get("status") != "PASS":
                raise AgentOSError("DONE 的 acceptance 必须是独立 verifier 返回的 PASS receipt")
            expected = row.get("input_fingerprint") or ""
            actual = acceptance.get("input_fingerprint") or acceptance.get("content_fingerprint")
            if expected and actual != expected:
                raise AgentOSError("DONE acceptance 与任务 input_fingerprint 不匹配")
            acceptance_value = acceptance

    # 所有判定完成后才提交一次状态变更，避免失败留下半写入。
    if blocker_value is not None:
        row["blocker"] = blocker_value
    if status == "DONE":
        row["evidence"] = list(refs)
        if acceptance_value is not None:
            row["acceptance"] = acceptance_value
    row["status"] = status
    row["history"].append({"at": now(), "event": f"status -> {status}",
                           "by": by or "", "reason": str(reason or ""),
                           "evidence": list(refs)})
    mission.log(f"task {task_id} status -> {status}", by)
    return row
