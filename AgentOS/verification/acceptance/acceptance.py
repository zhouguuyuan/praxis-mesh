"""验收门禁：**凭什么算完成**。

⭐ 与 `coop/` 的分工：多个 Agent 彼此都说「完成了」不构成全局交付；
本模块只看**证据**，不看谁说了什么。

门禁输出永远是**结构化缺口列表**（空列表才允许 DONE），而不是一句「不通过」——
缺口必须点名到 edge / acceptance / 缺的是哪一类，否则没法修。
"""
from __future__ import annotations

from AgentOS.core import persistence
from AgentOS.missions.dependencies import dependencies as mission_dependencies
from AgentOS.reality import workspace
from AgentOS.reality.code_analysis.anchors import anchor_problem
from AgentOS.reality.runtime_tracing import latest_valid_consumption
from AgentOS.reality.code_analysis.paths import audit_required_paths
from AgentOS.verification.contracts import contracts
from AgentOS.verification.evidence import evidence as evidence_mod
from AgentOS.verification.requirements import requirements
from AgentOS.verification.static_checks import checks


def evidence_revision_gaps(evidence, repo_root: str) -> list[dict]:
    """只检查显式输入闭包；普通证据不受通用 Git HEAD 变化影响。"""
    gaps: list[dict] = []
    for row in evidence:
        if "source_binding" not in row:
            continue
        eid = row.get("id", "")
        changed = workspace.content_binding_gaps(row["source_binding"], repo_root)
        if changed:
            gaps.append({"kind": "evidence-inputs-changed", "evidence": eid,
                         "paths": changed,
                         "detail": f"证据 {eid} 的已绑定输入/依赖/政策/证据文件已变化或不可测量；"
                                   "仅返修受影响范围，不要求无关模块重审"})
    return gaps


def task_dependency_gaps(task: dict, task_by_id: dict) -> list[dict]:
    unfinished = [dep for dep in task.get("depends_on") or ()
                  if task_by_id.get(dep, {}).get("status") != "DONE"]
    if not unfinished:
        return []
    task_id = task.get("task_id", "")
    return [{"kind": "task-dependency-open", "task": task_id,
             "dependencies": unfinished,
             "detail": f"Task {task_id} 的前置任务未完成：{unfinished}"}]


def finalize_gaps(mission, repo_root: str | None = None, *, check_anchors: bool = True,
                  runtime_root: str | None = None, check_revisions: bool = True) -> list[dict]:
    """返回结构化缺口；`[]` = 允许进入 DONE。⛔ 只读，不改状态。"""
    gaps: list[dict] = []
    data = mission.data
    # ⭐ 结构自检必须**先跑**：下面所有判据都按 id 取行，坏行会让它们抛 KeyError
    # （实测：acceptance 缺 id ⇒ finalize 退化成 rc=1 + traceback、Hook 从 rc=2 阻断变放行）。
    defects = checks.check(mission)["defects"]
    if defects:
        for defect in defects:
            gaps.append({"kind": "record-structural-defect", "check": defect.get("check", ""),
                         "where": defect.get("where") or defect.get("task") or defect.get("tasks"),
                         "owner": (data.get("owner") or {}).get("agent", ""),
                         "detail": defect.get("detail", "")})
        # 坏行不可继续参与判据：⛔ 不猜缺失的 id，直接以结构缺口收口。
        return gaps
    if not (data.get("owner") or {}).get("agent", ""):
        gaps.append({"kind": "owner-missing",
                     "detail": "Mission 必须且只能有一个 owner（owner.agent 为空）"})
    if not data.get("acceptance"):
        gaps.append({"kind": "acceptance-missing",
                     "detail": "没有 acceptance 条目 ⇒ 无法判全局完成"})
    # ⭐ 覆盖 = 「有一条**通过**的读数指向它」，⛔ 不是「有一个 id 指向它」。
    #    实测 `--ref "pytest -q → 3 failed" --accepts AC-1` 曾让 finalize 直接判 DONE。
    covered, unproven, failed = set(), {}, {}
    for row in data.get("evidence") or []:
        # 旧记录没有 `outcome` 字段：按历史口径仍计覆盖（⛔ 不用正则追溯改写已交付判词）；
        # 新增证据必须显式声明结果，且只有 PASS 能覆盖。
        outcome = evidence_mod.outcome_of(row) if row.get("outcome") else "LEGACY"
        for acceptance_id in row.get("accepts") or ():
            if outcome in ("PASS", "LEGACY"):
                covered.add(acceptance_id)
            elif outcome == "FAIL":
                failed.setdefault(acceptance_id, []).append(str(row.get("id", "")))
            else:
                unproven.setdefault(acceptance_id, []).append(str(row.get("id", "")))
    # 不根据时间戳或列表位置猜测因果：同一验收项存在未解决拒绝/未知时，
    # 旧PASS不能掩盖它。返修须amend对应冲突证据（原文留superseded），而非追加绿灯。
    covered.difference_update(failed)
    covered.difference_update(unproven)
    for item in data.get("acceptance") or []:
        if item["id"] not in covered:
            detail = f"验收项 {item['id']} 没有任何证据覆盖"
            if item["id"] in failed:
                gaps.append({"kind": "acceptance-evidence-failed", "acceptance": item["id"],
                             "evidence": sorted(failed[item["id"]]),
                             "detail": f"验收项 {item['id']} 的覆盖证据读数判为失败："
                                       f"{sorted(failed[item['id']])} ⇒ 修好后重新测量"})
                continue
            if item["id"] in unproven:
                gaps.append({"kind": "acceptance-evidence-not-passing", "acceptance": item["id"],
                             "evidence": sorted(unproven[item["id"]]),
                             "detail": f"验收项 {item['id']} 的证据没有可判读的通过读数："
                                       f"{sorted(unproven[item['id']])} ⇒ 重跑并记录命令 + 读数"})
                continue
            gaps.append({"kind": "acceptance-uncovered", "acceptance": item["id"],
                         "detail": detail})
    if data.get("requirements"):
        gaps.extend(requirements.gaps(mission))
    if data.get("mission_dependencies"):
        gaps.extend(mission_dependencies.gaps(
            mission, persistence.store_root(runtime_root or "")))
    evidence_ids = {row.get("id") for row in data.get("evidence") or []}
    task_by_id = {row.get("task_id"): row for row in data.get("tasks") or []}
    for task in task_by_id.values():
        tid = task.get("task_id", "")
        if not (task.get("owner") or {}).get("agent", ""):
            gaps.append({"kind": "task-owner-missing", "task": tid,
                         "detail": f"Task {tid} 没有 accountable owner"})
        if task.get("status") != "DONE":
            gaps.append({"kind": "task-not-done", "task": tid,
                         "detail": f"Task {tid} 状态 {task.get('status')!r} ≠ DONE"})
        if not task.get("evidence") or set(task.get("evidence") or ()) - evidence_ids:
            gaps.append({"kind": "task-evidence-missing", "task": tid,
                         "detail": f"Task {tid} 未引用有效 evidence"})
        gaps.extend(task_dependency_gaps(task, task_by_id))
    for edge in data.get("edges") or []:
        eid = edge["edge_id"]
        for field in ("contract", "owner", "why", "exit_condition"):
            if not str(edge.get(field) or "").strip():
                gaps.append({"kind": "edge-incomplete", "edge": eid, "field": field,
                             "detail": f"Edge {eid} 缺 {field}"
                                       "（反官僚：答不出防什么/何时可移除的闸不得存在）"})
        contract_ref = edge.get("contract")
        if isinstance(contract_ref, str) and contract_ref.strip():
            contract = contracts.resolve(contract_ref, runtime_root or "")
            if not contract.get("registered"):
                gaps.append({"kind": "edge-contract-unregistered", "edge": eid,
                             "contract": contract_ref,
                             "detail": (f"Edge {eid} 的契约 {contract_ref} 未登记："
                                        f"{contract.get('reason', '')}；先登记该版本再重新验收")})
        if check_anchors:
            for side in ("producer", "consumer"):
                why = anchor_problem(edge.get(side, ""), repo_root)
                if why:
                    gaps.append({"kind": "edge-anchor-unresolved", "edge": eid, "side": side,
                                 "detail": f"Edge {eid} 的 {side} 锚点解析不到：{why}"})
        if edge.get("status") != "VERIFIED":
            gaps.append({"kind": "edge-not-verified", "edge": eid,
                         "detail": f"Edge {eid} 状态 {edge.get('status')!r} ≠ VERIFIED"})
        if not edge.get("runtime_verified"):
            gaps.append({"kind": "edge-no-runtime-evidence", "edge": eid,
                         "detail": f"Edge {eid} 只有声明/实现，没有**运行期**消费证据"})
        else:
            runtime_root = persistence.store_root(runtime_root or "")
            event, problem = latest_valid_consumption(runtime_root, mission, edge,
                                                      repo_root or persistence.REPO_ROOT)
            if event is None:
                gaps.append({"kind": "edge-runtime-evidence-invalid", "edge": eid,
                             "detail": problem or "没有有效运行消费事件；需重新核验"})
        edge_evidence = set(edge.get("evidence") or ())
        if not edge_evidence:
            gaps.append({"kind": "edge-no-evidence-ref", "edge": eid,
                         "detail": f"Edge {eid} 没有指向任何 evidence id"})
        else:
            missing_evidence = sorted(edge_evidence - evidence_ids)
            if missing_evidence:
                gaps.append({"kind": "edge-evidence-missing", "edge": eid,
                             "evidence": missing_evidence,
                             "detail": f"Edge {eid} 引用了未登记的 evidence：{missing_evidence}"})
    edge_owner = {edge["edge_id"]: str(edge.get("owner") or "")
                  for edge in data.get("edges") or []}
    for gap in gaps:
        if gap.get("edge"):
            gap.setdefault("owner", edge_owner.get(gap["edge"], ""))
    gaps.extend(audit_required_paths(mission, repo_root or persistence.REPO_ROOT,
                                     runtime_root or ""))
    if check_revisions:
        gaps.extend(evidence_revision_gaps(data.get("evidence") or [],
                                           repo_root or persistence.REPO_ROOT))
    if mission.status in ("REJECTED", "SUPERSEDED"):
        gaps.append({"kind": "status-terminal", "status": mission.status,
                     "detail": f"当前状态 {mission.status} 为不可复活终态 ⇒ 必须开新 Mission"})
    for row in data.get("dissents") or []:
        if row.get("status") == "OPEN" and row.get("severity") == "blocking":
            gaps.append({"kind": "dissent-open", "dissent": row["dissent_id"],
                         "detail": f"阻断级异议 {row['dissent_id']} 仍未处置"
                                   f"（目标 {row.get('target')}）"})
    return gaps


def audit_text(mission) -> list[str]:
    """反官僚审计：列出缺 `why` / `exit_condition` 的 Edge。

    ⚠️ 证据输入绑定缺口有意**不进**这里：它由 `finalize_gaps` 统一检查；逐条列出会把
    真正的 Edge 缺口淹掉。证据重测时以 `--ref` 的实际读数为准。
    """
    out = []
    for edge in mission.edges:
        if not str(edge.get("why") or "").strip():
            out.append(f"{edge['edge_id']}：缺 why（它防的是什么故障？）")
        if not str(edge.get("exit_condition") or "").strip():
            out.append(f"{edge['edge_id']}：缺 exit_condition（什么条件下这条要求可移除？）")
    return out
